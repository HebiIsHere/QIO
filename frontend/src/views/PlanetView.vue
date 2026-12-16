<script setup lang="ts">
/**
 * 星球页（全屏覆盖层）—— 记忆星球页改版（契约 _MP-COMMON §3）。
 *
 * 结构：`.planet-view`（fixed 全屏、overflow: clip）内部多一层 `.planet-content`
 * （`inset: var(--chrome-top) var(--window-frame-inset) …` —— 可见内容区顶边 = 透明留白 + 标题条实际高度）。
 * 星球层与管理区都在这层里：
 * - 默认浏览态：管理区收起，星球在**内容区域**里水平+垂直居中（不再是整窗居中，
 *   所以球心比基线低半个标题条，这正是本轮要改对的位置）；
 * - 管理展开：管理区在右侧按 `--mp` 宽度展开，星球层靠 CSS 位移把球心挪到内容区左边缘，
 *   只剩右半球可见（左半球由视口裁切切掉，不是遮挡、不是缩小）；
 * - 窄窗口：管理内容排到星球下方，内容区整体一层纵向滚动。
 *
 * 三条边界（不能越）：
 * 1. 星球美术、相机参数、展开/收起连续体（入口小球 → 全屏）**原样保留**；
 * 2. 管理展开的进度只来自 C 的 `usePlanetManageTransition`（写 `--mp` / `data-mp` / `.managing`），
 *    本页不自己再造一套，也不通过调相机参数制造位移；
 * 3. 顶部全局栏（WindowChrome）不动：管理区只能在它下面展开。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from "vue";
import { usePlanetScene } from "../composables/usePlanetScene";
import { api, type PlanetTopicSummary, type TopicFingerprint } from "../services/api";
import { PlanetBrowseSession, VISIBLE_CAPACITY } from "../planet/browseSession";
import { spreadPositions } from "../planet/layoutSlots";
import { LEVEL_HW } from "../planet/topicData";
import { useSessionStore } from "../stores/session";
import QIcon from "../components/ui/QIcon.vue";
import { suppressTip, vQioTip } from "../composables/useQioTip";
import PageTools from "../components/planet/PageTools.vue";
import ManagementArea from "../components/planet/ManagementArea.vue";
import { usePlanetManageTransition } from "../composables/usePlanetManageTransition";
import { usePlanetPendingStore } from "../stores/planetPending";
import { useUiStore } from "../stores/ui";
import { prefersReducedMotion } from "../utils/motion";
import { CSS_SETTLE_FALLBACK, easePointsFromCssValue, evalCubicBezier } from "../utils/easing";
import { anchorSignatureOf, planetSession } from "../composables/planetSession";
import {
  abandonContinuum,
  advanceTo,
  beginClose,
  beginOpen,
  ENTRY_SELECTOR,
  isCurrent,
  planetContinuum,
  readEntryOrigin,
  resetContinuum,
  type EntryOrigin,
} from "../composables/planetContinuum";
import { ballLayoutReady, readBallSize } from "../planet/entryLayout";
import { vQioScrollbar } from "../composables/useQioScrollbars";
import { createAnimationScope } from "../planet/planetAnimationScope";

/**
 * 展开/收起的时间线（演示版，比任务02 的表格更慢一点，用户反馈原时长"过快"）：
 * 展开：先铺底 140ms → 内容淡入与相机小幅收敛同时进行 420ms（不再从小球拉近）
 * 收起：收势 180ms（轻微后撤 + 星球变淡、面板退场）→ 整体淡出 280ms → 卸载
 */
/**
 * 演示开关：把这条时间线整体放慢，方便逐帧观察「铺底 → 长大 → 聚焦 → 收势 → 收拢」的先后顺序。
 *
 * - `?planetdemo=slow` → 3 倍（沿用旧写法）；
 * - `?planetdemo=10` → 10 倍（任意 1–50 的数字都可以）；
 * - 不带参数 → 真实时长。
 *
 * 关键：**CSS 令牌与脚本时长必须用同一个 SPEED**。CSS 走 `--mo-3-*`（下面的 demoStyle），
 * 脚本用 `tokenMs()` 读同一批令牌 —— 两边一起放大，慢放出来的先后关系才和真实速度一致。
 * （踩过的坑：只用 CDP 放慢 CSS、脚本照跑，截图里量到的是两条完全不同的时间线。）
 */
const animationScope = createAnimationScope();
function isAlive(epoch: number): boolean {
  return !animationScope.disposed && isCurrent(epoch);
}
const demoRaw = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("planetdemo") : null;
const slowDemo = demoRaw !== null;
const SPEED = demoRaw === null
  ? 1
  : demoRaw === "slow"
    ? 3
    : Math.max(1, Math.min(50, Number.parseFloat(demoRaw) || 1));
const OPEN_MS = 600 * SPEED;
const SETTLE_MS = 210 * SPEED;
const FADE_MS = 500 * SPEED;
const demoStyle = slowDemo
  ? ({
      "--dur-planet-backdrop": `${250 * SPEED}ms`,
      "--dur-planet-in": `${600 * SPEED}ms`,
      "--dur-planet-settle": `${210 * SPEED}ms`,
      "--dur-planet-out": `${500 * SPEED}ms`,
      // 连续体走的是分层令牌：演示开关必须同时把它们放慢，否则
      // 「逐帧观察星球展开」在第四阶段之后就失效了（只剩铺底被放慢）。
      "--mo-3-prepare": `${210 * SPEED}ms`,
      "--mo-3-expand": `${600 * SPEED}ms`,
      "--mo-3-settle": `${250 * SPEED}ms`,
      "--mo-3-collapse": `${500 * SPEED}ms`,
    } as Record<string, string>)
  : undefined;

/**
 * Planet 连续体（第四阶段）：入口小球与全屏 Planet 是**同一个对象的不同尺度状态**。
 *
 * 进入：A 入口激活 → B 体量展开（从入口矩形的中心与直径连续长大）→ C 场景接管。
 * 退出：先降信息密度与收回浮层 → 体量收缩回**此刻**入口所在的位置 → 交还给小球。
 *
 * 为什么用 CSS transform 缩放整个星球层，而不是「让相机从远处推近」：
 * 相机会改变球体的投影与话题点分布，看起来像「另一个东西在靠近」；
 * 而变换同一层的像素，读起来才是「这一个东西变大了」。
 * 缩放用的变换原点在入口小球的球心，因此起点与小球完全重合（`alignStageToEntry`）。
 */
const stageStyle = ref<Record<string, string>>({});
/**
 * 是否已经打开「星球层的缩放过渡」。
 *
 * 为什么需要它：第一次把星球层摆到入口小球的尺度时，如果过渡已经打开，浏览器会把
 * 这次赋值当成「从 identity 变到小球尺度」的过渡 —— 在冷启动（首次构建 WebGL 场景、
 * 只有几帧每秒）时用户几乎看不到起点，接着又被 B 阶段的赋值打断，实测表现为「没长大」。
 * 所以先把尺度**无过渡**地落到入口位置，下一帧再开启过渡，B 阶段的放大才是干净的
 * 「从入口尺度长大到全屏构图」。
 */
const stageArmed = ref(false);
/** C 阶段：玻璃浮层进入、话题可交互 */
const layersIn = ref(false);
/** 球态的数据是否已经喂过（球态也要真实数据：没有话题，融合环就没有形状） */
let ballDataLoaded = false;
/** 球态数据最后一次加载的时间：球态常驻，太久没刷新会变陈旧，但也不能频繁重拉 */
let ballDataAt = 0;
/** 球态数据的最长保鲜期：超过就趁回到球态时后台刷一次（不阻塞任何动画） */
const BALL_DATA_TTL_MS = 30_000;
/**
 * 球态的信息密度。
 *
 * 必须**只此一处**定义：收起动画的终点与球态用的是同一个值，否则交接那一帧会「变样」
 * （实测过：收缩结束设 0.12、球态 0.55，回到对话页的瞬间话题点与网格会突然冒出来）。
 */
const BALL_REVEAL = 0.55;
/**
 * 收缩尾段从「全窗口画布」切到「球自己的布局」的门槛：
 * 屏幕上球直径 ≤ 入口球直径 × 这个倍数时切换。
 *
 * 取 1.35 的依据（`scripts/baseline/qa/planet-handoff-probe` 那批静态对照图）：
 * 球布局的画布就是 108px（= 球自己的分辨率），放大 1.35 倍仍然连续、只是略软；
 * 而全窗口画布缩到 0.14 倍时，1 设备像素宽的轮廓线会被降采样成**断续的点**。
 * 再往上（1.5 倍以上）球开始明显发虚，所以停在 1.35。
 */
const TAIL_SWITCH_RATIO = 1.35;
/**
 * 铺底（把对话页盖住的那层虚空）。
 *
 * 它必须与「星球长大 / 收拢」**同一刻开始、同一刻结束**：
 * - 进入：阶段 B 开始的那一刻打开（过渡时长 = `--mo-3-expand`，与长大同长）；
 * - 退出：收缩开始的那一刻关闭（过渡时长 = `--mo-3-collapse`，与收拢同长）。
 *
 * 为什么不用 `entered`（阶段 A 就置位）：阶段 A 之后还要等话题数据与渲染就绪，
 * 那段时间长度不确定 —— 铺底会先自己走完，等星球真正开始长大时对话页早就黑掉了，
 * 用户看到的是「先黑屏，再突然出现一个星球」（实测反馈）。
 */
const curtainOn = ref(false);
/**
 * 收缩尾段：星球层切到「入口小球那套布局」渲染（画布 = 球自己的尺寸）。
 *
 * 它只改布局（画布尺寸 + 居中），**不动**与入口小球的关系（z-index / pointer-events /
 * 透明度仍是展开态的那一套）—— 那些属于球态 `.ball`，交接时才切。
 * 见 runCollapseMotion 的说明。
 */
const tailMode = ref(false);
/** 当前这次连续体的代号（与 planetContinuum.epoch 对应） */
let continuumEpoch = 0;

/**
 * 读一个时长令牌（ms）。
 *
 * 优先读星球页自己的元素：`?planetdemo=slow` 会把 `--mo-3-*` 覆盖在 `.planet-view` 上，
 * 如果只读 `:root`，JS 阶段推进仍然是原速 —— 慢放演示就在 B 阶段「演示未完、状态先到」，
 * 逐帧观察反而变得不可靠。reduced-motion 下令牌本身已经被压缩，这里不需要再判断。
 */
function tokenMs(name: string, fallback: number): number {
  try {
    const el = (rootRef.value as HTMLElement | null) ?? document.documentElement;
    const raw = getComputedStyle(el).getPropertyValue(name).trim();
    const v = parseFloat(raw);
    if (!Number.isFinite(v)) return fallback;
    return raw.endsWith("ms") ? v : v * 1000;
  } catch {
    return fallback;
  }
}

function sleep(ms: number): Promise<boolean> {
  return animationScope.sleep(Math.max(0, ms));
}

/**
 * 等渲染缓过来再开始「体量展开」。
 *
 * 为什么需要它：首次打开星球时，WebGL 场景初始化、着色器编译、话题数据装配会把主线程
 * 阻塞一段（实测冷启动 1.5–3.4s，软件渲染更久）。如果展开动画在这段时间里跑，浏览器
 * 一帧都画不出来，等主线程恢复时过渡早已「走完」——用户看到的是星球**直接跳出来**，
 * 而不是从小球长大（真实界面探针实测：整段采样没有任何中间态）。
 *
 * 所以：连续几帧的帧间隔恢复正常才继续；超过上限也不硬等（宁可少一点动画，不可卡住）。
 */
async function waitForSmoothFrames(minFrames = 3, maxWaitMs = 1500): Promise<void> {
  const started = performance.now();
  let good = 0;
  let last = performance.now();
  while (performance.now() - started < maxWaitMs) {
    const now = await animationScope.waitFrame();
    if (now === null) return;
    const dt = now - last;
    last = now;
    good = dt <= 120 ? good + 1 : 0;
    if (good >= minFrames) return;
  }
}

/**
 * 把星球层摆到「入口小球此刻所在的位置与尺度」。
 *
 * k = 入口小球半径 / 球体在屏幕上的半径；再平移，使球心落在入口中心上。
 * 拿不到球体真实尺寸（WebGL 不可用 / 场景未就绪）时返回 null，
 * 调用方退化成「不做缩放」——降级不崩、也不假装连续。
 *
 * 坐标一律用**布局值**：星球层自身带着 `scale()`，`getBoundingClientRect()` 给的是缩放后的
 * 位置，第二次打开时会算出错误的起点（详见 usePlanetScene.sphereScreenRect 的说明）。
 */
function alignStageToEntry(origin: EntryOrigin | null): number | null {
  if (!origin) {
    stageStyle.value = {};
    return null;
  }
  const sphere = planet.sphereScreenRect();
  if (!sphere || !Number.isFinite(sphere.radius) || sphere.radius <= 0) {
    stageStyle.value = {};
    return null;
  }
  const k = Math.max(0.02, Math.min(1, origin.r / sphere.radius));
  stageStyle.value = stageStyleForScreenGeometry(origin, sphere, k);
  // 把算出来的缩放回传：调用方（球态）需要它来算环宽补偿，
  // 不能在同一帧里再读一次 transform（那时新的 scale 还没落到样式上）
  return k;
}

/**
 * 让球体在**屏幕上**落在指定的球心与半径上 → 星球层的变换（布局坐标）。
 *
 * 变换以元素左上角为原点：先把球心换算成层内坐标，再把目标位置换算回位移。
 * `clampK` 用来区分两种用法：对齐入口小球时必须 ≤ 1（球态），而收缩尾段换布局后
 * 允许 > 1（球布局的画布只有 108px，屏幕上的球比它大一点）。
 */
function stageStyleForScreenGeometry(
  target: { cx: number; cy: number; r: number },
  sphere: { cx: number; cy: number; radius: number },
  clampK?: number,
): Record<string, string> {
  const { left, top } = layoutOrigin(stageRef.value);
  const raw = target.r / sphere.radius;
  const k = Math.max(0.02, clampK === undefined ? Math.min(8, raw) : Math.min(clampK, raw));
  const tx = target.cx - left - k * (sphere.cx - left);
  const ty = target.cy - top - k * (sphere.cy - top);
  return {
    "--stage-tx": `${tx.toFixed(2)}px`,
    "--stage-ty": `${ty.toFixed(2)}px`,
    "--stage-k": String(k),
  };
}

/** 星球层此刻的缩放与位移：读 computed transform —— 过渡进行中它就是当前插值 */
function currentStageTransform(): { k: number; tx: number; ty: number } | null {
  const stage = stageRef.value;
  if (!stage) return null;
  const m = String(getComputedStyle(stage).transform).match(/matrix\(([^)]+)\)/);
  if (!m) return null;
  const parts = m[1].split(",").map((v) => Number.parseFloat(v));
  if (parts.length < 6 || parts.some((v) => !Number.isFinite(v)) || parts[0] <= 0) return null;
  return { k: parts[0], tx: parts[4], ty: parts[5] };
}

/**
 * 布局坐标点 → 屏幕坐标。
 *
 * 层的变换以**自身左上角**为原点（`transform-origin: 0 0`），而布局坐标是相对视口的，
 * 所以要先减掉层的布局原点。收缩尾段换布局之前，就是靠它把「球此刻在屏幕上的球心」
 * 从当时的变换里读出来。
 */
function layoutToScreen(
  x: number,
  y: number,
  t: { k: number; tx: number; ty: number },
  frame: { left: number; top: number },
): { cx: number; cy: number } {
  return {
    cx: frame.left + t.tx + t.k * (x - frame.left),
    cy: frame.top + t.ty + t.k * (y - frame.top),
  };
}

/** 元素在页面里的布局坐标（不含祖先上的 transform）：累加 offsetParent 链 */
function layoutOrigin(el: HTMLElement | null): { left: number; top: number } {
  let left = 0;
  let top = 0;
  let node: HTMLElement | null = el;
  while (node) {
    left += node.offsetLeft;
    top += node.offsetTop;
    node = node.offsetParent as HTMLElement | null;
  }
  return { left, top };
}

/** 信息密度补间：0 = 抽象态，1 = 完整 Planet。用 rAF 而不是 CSS —— 密度是场景参数 */
function revealRamp(from: number, to: number, ms: number): Promise<"completed" | "cancelled"> {
  if (animationScope.disposed) return Promise.resolve("cancelled");
  if (prefersReducedMotion() || ms <= 0) {
    planet.setReveal(to);
    return Promise.resolve("completed");
  }
  const started = performance.now();
  return animationScope.animate((now) => {
    const t = Math.min(1, (now - started) / ms);
    // 起步不僵硬、结尾柔和收束：与低频曲线同族（不是线性）
    const eased = 1 - Math.pow(1 - t, 3);
    planet.setReveal(from + (to - from) * eased);
    return t < 1;
  }).finished;
}

/**
 * `seq` 是父级给的「这次打开」的序号：关闭回调把它带回去，
 * 父级只认当前序号 —— 关闭动画期间用户又打开一次时，迟到的旧回调不会关掉新层。
 */
type PlanetTab = "topic" | "knowledge" | "entity" | "memory";

const props = withDefaults(
  defineProps<{
    seq?: number;
    open?: boolean;
    /** 外层（对话页记忆提醒 / 深链）要求打开时定位到哪个页签。 */
    initialTab?: PlanetTab;
    /** 待确认页里要定位的那一条事项 id（真实 id，不猜）。 */
    focusPendingId?: string | null;
  }>(),
  { open: true, initialTab: "topic", focusPendingId: null },
);
const emit = defineEmits<{ close: [seq?: number] }>();

const session = useSessionStore();
const ui = useUiStore();

const canvasRef = ref<HTMLCanvasElement | null>(null);
/** 根元素：时长令牌要从这里读（演示开关把 `--mo-3-*` 覆盖在这一层） */
const rootRef = ref<HTMLElement | null>(null);
/** 星球层容器：缩放加在它身上（入口小球 → 全屏 Planet 的连续体） */
const stageRef = ref<HTMLElement | null>(null);
const planet = usePlanetScene(canvasRef);

/* ======================================================================
   管理区（契约 §3.3 / §4.1）：唯一进度来源是 C 的 usePlanetManageTransition。
   它在本页根元素上写 `--mp`（0..1）、`data-mp` 与 `.managing`；本页样式只消费这些，
   不自己再造一套进度控制，也不碰球体旋转（旋转由场景内的 setManageYaw 负责）。
   ====================================================================== */
const manage = usePlanetManageTransition({ rootRef, planet });
/** 管理区是否展开（**目标态**：Esc 分层、面板交互等逻辑用它） */
const managementOpen = manage.expanded;
/**
 * 管理态类名跟**当前进度**走（不是目标态）。
 *
 * 为什么：点「收起」那一刻目标态就变成 false，如果类名也跟着立刻撤掉，管理区会在收起的
 * 第一帧直接消失、左移后的裁切也提前解除 —— 收起就没有过程了。契约 §4.1 本来就把
 * `.managing` 交给 progress 管（composable 自己也写），这里用同一个判据（progress > 0），
 * 并且只在跨过 0 时更新一次（不逐帧触发重渲染）。
 */
const managingActive = ref(false);
watch(
  () => manage.progress.value,
  (progress) => {
    const active = progress > 0;
    if (active !== managingActive.value) managingActive.value = active;
  },
  { flush: "sync" },
);
/** 首次展开才挂载管理区，之后 v-show 保活（条目 / 草稿 / 浏览位置都不重置） */
const managementMounted = ref(false);
/** 管理区实例：Esc 分层时先问它「这一层能不能退」（搜索 / 待处理 / 整理记录先退一层） */
const managementRef = ref<{ escapeLayer?: () => boolean; focusTopicList?: () => boolean } | null>(null);
/** 页面工具行实例：Esc 退出搜索后把焦点交回真实搜索入口（不是伪造焦点） */
const pageToolsRef = ref<{ focusSearch?: () => void } | null>(null);
/** 外部落点请求：对话页记忆提醒 / 深链 / 页面工具行搜索 */
const requestView = ref<PlanetTab | null>(null);
const requestFocusId = ref<string | null>(null);
const requestSeq = ref(0);
const searchTicket = ref(0);
/**
 * 「回到话题列表」请求代号（星球 WebGL 降级的入口用）。
 *
 * 只把管理区切到记忆标签页还不够：记忆页可能正停在某个旧话题的概览/讨论记录里，
 * 所以用独立代号要求它真的回到列表层（与定位某个话题是两条不同的信号）。
 */
const listTicket = ref(0);
/**
 * 降级入口的焦点交接待办：等管理区**真的可见**（进度 > 0，面板 visibility 才打开）后，
 * 再把焦点交给列表里的真实搜索入口。目标态（managementOpen）一打开就撤卡，
 * 但第一帧面板仍可能是 visibility:hidden —— 那时 focus 会被浏览器忽略。
 */
let focusTopicListAfterExpand = false;
/** 用户**真的点了话题点**时同步给记忆页的话题 id（自动聚焦/重开都不算，避免无请求地展开） */
const focusedTopicId = ref<string | null>(null);
/** 管理区状态回传给根元素的只读验收属性（data-tab / data-view），不参与布局 */
const manageTab = ref<"memory" | "knowledge" | "entity">("memory");
const manageView = ref<"tabs" | "pending" | "records" | "search" | "cardref">("tabs");
/** 「待处理」真实数量：角标的唯一来源（B 的 store；读取失败时保留上一次的值） */
const pendingStore = usePlanetPendingStore();
/** 锚点切换（继续讨论 / 从这里继续）的进行中与失败原因：唯一定义处 */
const anchorBusy = ref(false);
const anchorError = ref("");

/* ---- 左右排布 / 上下排布：判定口径见契约 §3.4 与 Lead 的实测说明 ---- */
/**
 * 上下排布的绝对下限（内容区宽度）。
 *
 * 为什么是 **880** 而不是原来保守的 1024：上下排布会把星球区压到
 * clamp(240px, 40vh, 360px)，球体半径随之变小 —— 也就是「展开后直径不变」不成立。
 * 按真实几何算，900×700 时：内容宽 900 − 管理区 46vw≈414 = 486 ≥ 半径 316.87×1.15=364，
 * 其实放得下左右排布；1024 更是绰绰有余。所以断点下调到 880：
 * 再窄时管理区最小宽度 380 会吃掉过多可用宽度、右半球开始被压，才退上下排布。
 */
const STACK_MIN_WIDTH = 880;
/** 左右排布的安全余量：管理区左侧要留出「球体半径 × 1.15」，右半球才不会被管理区压住 */
const STACK_SPHERE_RATIO = 1.15;
const contentRef = ref<HTMLElement | null>(null);
const contentWidth = ref(0);
/** 尺寸/聚焦变化后强制重算一次几何（sphereScreenRect 不是响应式的） */
const layoutTick = ref(0);
let contentObserver: ResizeObserver | null = null;

/** 管理区在宽屏下的目标宽度（与 CSS 的 --mp-w 同一份计算，样式与判定不能两套口径） */
function manageWidthFor(width: number): number {
  return Math.min(640, Math.max(380, width * 0.46));
}

const stacked = computed(() => {
  void layoutTick.value;
  const width = contentWidth.value;
  if (!width) return false;
  if (width < STACK_MIN_WIDTH) return true;
  const sphere = planet.sphereScreenRect();
  const radius = sphere?.radius && sphere.radius > 0 ? sphere.radius : (contentRef.value?.clientHeight ?? 0) * 0.3;
  return width - manageWidthFor(width) < radius * STACK_SPHERE_RATIO;
});

function measureContent() {
  contentWidth.value = contentRef.value?.clientWidth ?? 0;
  layoutTick.value += 1;
}


/**
 * 外部定位请求：打开星球 → 展开管理区 → 落到指定视图/条目。
 * 落点解析、返回路径与状态保活都在管理区里（这里只发请求，不复制面板逻辑）。
 */
watch(
  () => [props.open, props.initialTab, props.focusPendingId] as const,
  ([open, tab, focusId]) => {
    if (!open) return;
    if (focusId) {
      requestManagement("memory", focusId);
      return;
    }
    if (tab && tab !== "topic") requestManagement(tab, null);
  },
  { flush: "post" },
);

/**
 * 球态：没打开星球时，星球层不是消失，而是缩在入口位置**继续渲染真实星球**。
 *
 * 这是原设计（单一 3D 场景 + 相机状态）的落地：入口小球 = 同一个场景、同一个渲染器
 * 缩到入口尺度，平常慢速自转；点击后从入口位置连续长大，结束后聚焦当前在聊的话题点。
 * three.js 是懒加载的：在它就绪前 `planetContinuum.ballLive` 还是 false，
 * 那时入口由 `PlanetOrb`（2D 压缩态）顶着首屏，就绪后再把位置让给真实渲染。
 */
const ballMode = computed(() => !props.open && planetContinuum.ballLive);
/** 入口几何变化（拖动 / 贴边 / 隐藏）的观察器：球态要跟着入口走 */
let entryObserver: MutationObserver | null = null;
let entryResizeObserver: ResizeObserver | null = null;
/** 贴边补间期间的逐帧跟随（见 followSnap 的说明） */
let snapFollowRaf = 0;

/** 球态：入口不透明度（贴边隐藏时对话页那枚球会变淡，真实渲染要跟着一起变） */
const ballOpacity = ref(1);

function entryEl(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  return document.querySelector(ENTRY_SELECTOR) as HTMLElement | null;
}

/** 把球态对齐到入口当前位置与尺度（拖动、贴边、隐藏都走这里） */
function syncBall() {
  if (!ballMode.value) return;
  const k = alignStageToEntry(readEntryOrigin());
  const el = entryEl();
  ballOpacity.value = el ? Number(getComputedStyle(el).opacity || 1) : 1;
  // 球态也用同一套「按球体屏幕直径成比例」的宽度（k≈1 时就是球自身的直径）
  const sphere = planet.sphereScreenRect();
  planet.setRingScreenWidth(ringTargetWidthFor(sphere ? 2 * sphere.radius * (k ?? 1) : null));
  planet.resize(true);
}

/**
 * 球态布局就位后再对齐（最多等几帧）。
 *
 * 现场（2026-09-22 用户反馈「星球打开又缩小后消失了」）：体量收缩会把舞台摆到
 * 「入口半径 ÷ **整窗画布**上的球体半径」这个起点尺度上；如果这时球态接管了
 * （父级把 open 置回 false），而 `.ball` 还没落到 DOM，那么按整窗几何算出来的尺度
 * 就会留在舞台上 —— 画布下一秒变成 `--ball-size`（108px），球被乘成几个像素的点，
 * 看起来就是「星球消失了」（实测 1513 宽的窗口里 k=0.075 → 8px）。
 *
 * 所以球态这一侧先确认「画布已经是球尺寸」再写尺度：没到位就下一帧再看，
 * 上限几帧（正常情况一帧内就切好），不会无限等。
 */
function syncBallWhenLaidOut(attempt = 0): void {
  if (animationScope.disposed || !ballMode.value) return;
  const canvas = canvasRef.value;
  const ballSize = readBallSize(rootRef.value);
  const laidOut = !canvas || ballLayoutReady(canvas.offsetWidth, ballSize);
  if (!laidOut && attempt < 30) {
    // 上限放宽到约半秒：宁可晚一点对齐，也不要用过渡帧的几何把球写死在错误的小尺度上
    animationScope.requestFrame(() => syncBallWhenLaidOut(attempt + 1));
    return;
  }
  if (!laidOut) return; // 仍然没到位：交给画布尺寸观察者，等它真的变成球尺寸再对齐
  syncBall();
}

/**
 * 屏幕上的环该有多宽。
 *
 * 环宽是按屏幕像素定的（设计值 5/3.25/2px ≈ 球体直径的 0.6%）。整层缩小时像素宽也一起被缩掉，
 * 所以要把目标宽度按当前缩放铺回去 —— 但**目标宽度必须与球体屏幕直径成比例**，
 * 否则就不是「等比例缩小」了：曾经为了「看得见」把它定成固定的 1.7px，
 * 结果在 108px 的球上占了 1.8%（全屏才 0.67%），小球看起来是一圈圈加粗的同心环。
 *
 * 目标 = 球体屏幕直径 × 0.75%（与全屏的 0.6% 同量级），**保底 1.3px** ——
 * 1px 虽然还在（方案 A 之后不再被降采样抹掉），但三层环的半透明叠加会变得太淡、
 * 反而读不出环的结构；1.3px 是「看得见」与「不像加粗同心环」之间的实测折中。
 *
 * 注意这里只算**目标屏幕宽度**，倍数交给渲染器在渲染前按当时几何现算
 * （见 usePlanetScene.setRingScreenWidth）：调用方自己换算倍数踩过坑 ——
 * 尾段换布局的那一帧用旧倍数画出了一圈 12px 的粗环，就是用户看到的「缩小途中闪现」。
 */
function ringTargetWidthFor(sphereDiameterPx: number | null): number {
  const proportional = sphereDiameterPx !== null ? sphereDiameterPx * 0.0075 : LEVEL_HW[0];
  return Math.max(1.3, Math.min(LEVEL_HW[0], proportional));
}

/** 按星球层**当前**的屏幕几何更新环宽目标（缩放由 CSS 补间驱动，所以每帧读一次） */
function applyRingWidth() {
  const k = currentStageTransform()?.k ?? 1;
  const sphere = planet.sphereScreenRect();
  // 球体在**屏幕上**的直径 = 画布内半径 × 当前缩放
  const diameter = sphere ? 2 * sphere.radius * k : null;
  planet.setRingScreenWidth(ringTargetWidthFor(diameter));
}

function trackRingWidth(ms: number) {
  if (animationScope.disposed) return;
  if (prefersReducedMotion()) {
    applyRingWidth();
    return;
  }
  const started = performance.now();
  animationScope.animate((now) => {
    applyRingWidth();
    return now - started < ms;
  });
}
/**
 * 球态的数据。
 *
 * 为什么需要：融合环的形状来自**真实话题点**（SDF 融合）。没有话题时 `levelField` 全为
 * 正无穷，小球上只剩一个轮廓空圈 —— 实测就是这样（`windowSize=0`）。
 * 所以球态也要取一次轻量数据（概览 + 第一批窗口），并且**不聚焦任何话题**：
 * 球态要保持慢速自转，聚焦会把它钉在一个点上。
 */
async function loadBallData(force = false) {
  if (ballDataLoaded && !force) return;
  // 保鲜期：球态常驻，数据会陈旧；但也不能每次回到球态都重拉
  if (force && ballDataLoaded && Date.now() - ballDataAt < BALL_DATA_TTL_MS) return;
  ballDataLoaded = true;
  try {
    const [t, overview] = await Promise.all([api.listTopics(), api.planetOverview()]);
    if (animationScope.disposed) return;
    topics.value = t.topics;
    const page = await api.planetBrowse({
      direction: "forward",
      count: VISIBLE_CAPACITY,
      current_topic_id: session.currentTopicId ?? null,
    });
    if (animationScope.disposed) return;
    nextCursor = page.next_cursor;
    sessionSeed = page.seed;
    browse.setSequence(page.items);
    browse.fill(
      performance.now(),
      spreadPositions(VISIBLE_CAPACITY, page.seed).map(
        (d) => [d.x, d.y, d.z] as [number, number, number],
      ),
    );
    const anchorTopic = pickTopicSummary(overview.topics, session.currentTopicId);
    if (anchorTopic && !browse.windowSlots().some((i) => i?.topic_id === anchorTopic.topic_id)) {
      browse.pinTopic(anchorTopic);
    }
    planet.attachBrowse(browse, { seed: page.seed, onWindowChange: syncWindow });
    planet.setTopics([]);
    syncWindow();
    ballDataAt = Date.now();
    // 数据到位后重新对齐一次：环的形状变了，但位置/尺度不变
    syncBall();
  } catch (e) {
    if (animationScope.disposed) return;
    // 失败就让下次进入球态时再试；小球继续用轮廓顶着（不假装有内容）
    ballDataLoaded = false;
    ballDataAt = 0;
    console.warn("[planet] 入口小球的数据加载失败：", e);
  }
}

function startEntryWatch() {
  stopEntryWatch();
  const el = entryEl();
  if (!el) return;
  // 入口是用 left/top 像素定位的（useFloatingWindow 拖动时直接改内联样式），
  // 所以盯 style/class 就能实时跟上；ResizeObserver 管窗口变化。
  if (typeof MutationObserver !== "undefined") {
    entryObserver = new MutationObserver(() => {
      syncBall();
      // 贴边是 **CSS 过渡**：内联 left/top 只在开始时改一次，之后每一帧的位置变化不会触发
      // 属性观察器。只靠观察器的话，星球本体会停在原地，等过渡结束才「闪现」靠边
      // （用户实测反馈：「松开手后标注有动画，星球本身没有」）。所以过渡期间逐帧跟随。
      if (el.classList.contains("fw-snapping")) followSnap();
    });
    entryObserver.observe(el, { attributes: true, attributeFilter: ["style", "class"] });
  }
  if (typeof ResizeObserver !== "undefined") {
    entryResizeObserver = new ResizeObserver(() => syncBall());
    entryResizeObserver.observe(el);
  }
  window.addEventListener("resize", syncBall);
}

/** 贴边补间进行中：每帧把球态对齐到入口当前位置，直到 `fw-snapping` 被摘掉 */
function followSnap() {
  if (snapFollowRaf || animationScope.disposed) return;
  const step = () => {
    snapFollowRaf = 0;
    if (animationScope.disposed) return;
    syncBall();
    const el = entryEl();
    if (ballMode.value && el?.classList.contains("fw-snapping")) {
      snapFollowRaf = animationScope.requestFrame(step);
    } else {
      syncBall(); // 收尾再对齐一次，避免停在过渡的中间值上
    }
  };
  snapFollowRaf = animationScope.requestFrame(step);
}

function stopEntryWatch() {
  entryObserver?.disconnect();
  entryObserver = null;
  entryResizeObserver?.disconnect();
  entryResizeObserver = null;
  if (snapFollowRaf) animationScope.cancelFrame(snapFollowRaf);
  snapFollowRaf = 0;
  window.removeEventListener("resize", syncBall);
}

/**
 * 关闭动画进行中（相机拉回 overview），防止重复关闭/重复交互。
 *
 * 声明位置要在下面的球态 watcher **之前**：那个 watcher 带 `immediate: true`，
 * setup 期间就会同步跑一次「进入球态」分支并写这两个 ref —— 写在后面就是
 * 「Cannot access 'closing' before initialization」：整个球态分支被打断
 * （入口对齐、跟随入口拖动、球态数据刷新全部不生效），而且只有从设置页回来
 * （ballLive 已经是 true、球态 watcher 首次就命中）才会暴露。
 */
const closing = ref(false);
/** 收起第一段「收势」进行中（还没开始整体淡出） */
const settling = ref(false);

/**
 * 球态与展开态之间的切换。
 *
 * 球态 = 真实场景缩到入口尺度常驻：低帧率、慢速自转、只显示抽象态（球 + 融合环）。
 * 它替代了「关掉就不渲染」的旧行为 —— 入口小球从此就是这颗星球本身，而不是另画的一张图。
 */
watch(
  ballMode,
  async (on) => {
    if (on) {
      planet.setPaused(false);
      planet.setLowPower(true);
      planet.setIdleSpin(true);
      // 密度低一档即可（小球不该扛信息），但保留话题点：这样它读起来是「缩小的星球」，
      // 而不是一个只有环的空壳
      planet.setReveal(BALL_REVEAL);
      /**
       * 球态不进 armed（不开过渡）：拖动要跟手，而且**不能**让第一次赋值被当成过渡起点。
       * 踩过的坑：`.planet-view.armed .planet-stage` 的过渡规则写在球态规则之后、特异性相同，
       * 会把它盖掉 —— 于是球态的 scale 停留在过渡起点（1），小球看起来没缩下去。
       */
      stageArmed.value = false;
      layersIn.value = false;
      curtainOn.value = false;
      // 球态自带球布局；尾段那个类到此为止（两者是同一种布局，交接不跳）
      tailMode.value = false;
      closing.value = false;
      settling.value = false;
      // 等 `ball` 类落到 DOM：画布尺寸要变成球的大小，之后测出来的球体半径才是小球的
      // 真实半径（否则会拿全屏尺寸去算尺度，球会被画得很小）
      await nextTick();
      if (animationScope.disposed) return;
      // 再确认一次布局真的落到球尺寸：被打断的收起留下的全屏几何绝不能用来写尺度
      // （否则球会被乘成几个像素的点，用户看到的是「星球消失了」）
      syncBallWhenLaidOut();
      startEntryWatch();
      // 回到球态时顺手刷一次数据（有保鲜期，不会每次都拉）
      void loadBallData(true);
    } else {
      planet.setLowPower(false);
      planet.setIdleSpin(false);
      stopEntryWatch();
    }
  },
  { immediate: true },
);
// 场景返回的是 ref 容器对象（普通对象里的 ref 在模板中不会自动解包），
// 这里显式取值：否则 HUD 会渲染出 ref 对象本身。
const webglOK = computed(() => planet.webglOK.value);
const fpsText = computed(() => planet.fps.value);
const cameraStateText = computed(() => planet.cameraState.value);
/**
 * 降级卡只在「WebGL 不可用 + 星球已打开 + 不在球态 + 管理区确实收起」时出现。
 *
 * 判据同时看目标态与进度态，两者都不是新状态：
 * - `managementOpen`（目标态）在点降级按钮的那一刻就为 true，所以展开的**第一帧**就把整张卡
 *   （含按钮）撤下，不会出现「卡还挂在管理区上面」的遮挡；
 * - `managingActive`（进度态）在收起动画跑完前仍为 true，卡片等管理区真的收回去再回来，
 *   也不会在收起过程中盖住正在退场的内容。
 */
const webglFallbackVisible = computed(
  () => !webglOK.value && !ballMode.value && props.open && !managementOpen.value && !managingActive.value,
);
/** 指针指向的话题点（场景 raycast 结果）与它的简短名称 */
const hoverTopicId = computed(() => planet.hoverTopicId?.value ?? null);
const hoverLabel = computed(() => planet.hoverLabel?.value ?? null);
/** 悬停标签的定位样式（在脚本里算，模板里不写嵌套模板字符串） */
const hoverLabelStyle = computed(() =>
  hoverLabel.value ? { left: hoverLabel.value.x + "px", top: hoverLabel.value.y + "px" } : undefined,
);
/** 选中话题的固定名称标签（悬停标签优先显示，避免两个标签叠在一起） */
const selectedLabel = computed(() => planet.selectedLabel?.value ?? null);
const selectedLabelStyle = computed(() =>
  selectedLabel.value ? { left: selectedLabel.value.x + "px", top: selectedLabel.value.y + "px" } : undefined,
);
const topics = ref<TopicFingerprint[]>([]);
/**
 * 浏览会话：序列 / 游标 / 展示窗口（见 planet/browseSession.ts）。
 * 星球上「同时显示哪些话题」由它决定，渲染层只负责画；总话题数无上限，
 * 同屏数量固定 ≤ VISIBLE_CAPACITY（融合环 shader 的 uniform 上限是 16）。
 */
const browse = new PlanetBrowseSession({ capacity: VISIBLE_CAPACITY });
/** 当前展示窗口里的 topic_id（用于断言 / 调试，也用于判断话题是否已经可见） */
const windowTopicIds = ref<(string | null)[]>([]);
/** 后端浏览游标：只有它知道「下一批」是什么、以及是否已经绕完一圈 */
let nextCursor: string | null = null;
let sessionSeed: number | null = null;
let prefetching = false;
/** 收起动作的代号：期间被重新打开时，旧收尾的续行必须放弃写状态与 emit */
let closeEpoch = 0;
/** 「正在收起」= 收势或淡出任一阶段：这段时间里画布/列表/起点等交互都要锁住 */
const isClosing = computed(() => closing.value || settling.value);
/**
 * 星球层正处在缩放中间态（入口小球 ↔ 全屏 Planet 的路上）。
 * 这时画布上的坐标不再对应真实球面（raycast 会把点算偏），所以命中与聚焦必须锁住；
 * 缩放结束后（或根本没能对齐、走的是降级路径）就恢复可交互。
 */
const stageMidScale = computed(() => {
  const k = stageStyle.value["--stage-k"];
  return k !== undefined && k !== "1";
});
/** 入场：铺底之后内容层淡入（用类切换而不是 keyframes，见样式注释） */
const entered = ref(false);
/** 首次数据加载失败原因（话题列表/位置）——不能只留一个空球让用户猜 */
const loadError = ref("");
/**
 * 失败的技术细节（接口路径、状态码、原始响应）。
 *
 * 第四阶段：普通模式的第一行必须是**人话**。实测截图里第一行是
 * 「星球数据加载失败：/api/planet/overview -> 500: {...}」——那是给排查看的。
 * 细节不删除（用户与排查都要用），但折叠在后面，不在第一眼抢注意力。
 */
const loadErrorDetail = ref("");
/** 首次数据仍在加载：长等待要有明确提示，不以空球冒充完整内容 */
const dataLoading = ref(false);
/** 画布尺寸观察器：布局变化（管理区展开/窗口缩放）时同步 WebGL 渲染尺寸 */
let canvasObserver: ResizeObserver | null = null;

function startContentObserver() {
  if (typeof ResizeObserver === "undefined" || !contentRef.value) return;
  contentObserver = new ResizeObserver(() => {
    measureContent();
    // 管理区展开/收起改变了画布尺寸：星球侧唯一允许的动作就是「跟上一层尺寸」。
    // 这里**不做**任何重对焦/居中补间：管理态下画布中心已经被位移挪到内容区左边缘，
    // 再居中一次会把焦点话题转到「只剩半个」（Lead 实测口径）。
    planet.resize();
  });
  contentObserver.observe(contentRef.value);
  measureContent();
}

function stopContentObserver() {
  contentObserver?.disconnect();
  contentObserver = null;
}

onMounted(() => {
  // 内容区尺寸观察：管理区开合与窗口缩放时同步画布尺寸（管理态下星球侧唯一允许的反应）
  startContentObserver();
  // 「待处理」真实数量进页面就取一次（角标不能是装饰；读取失败保留上一次的值）
  void pendingStore.refresh();
});

onUnmounted(() => {
  stopContentObserver();
});

/** 管理区状态回传（根元素上的 data-tab / data-view 只读读数） */
function onManageState(state: {
  tab: "memory" | "knowledge" | "entity";
  view: "tabs" | "pending" | "records" | "search" | "cardref";
}) {
  manageTab.value = state.tab;
  manageView.value = state.view;
}

/**
 * 预挂载管理区内容（**不能**等展开的那一刻才第一次挂载）。
 *
 * Lead 逐帧实测：管理区首次挂载（含 25 条话题列表）要在主线程上花 200–330ms，
 * 如果它压在展开动画的第一帧之前，`startedAt` 到第一个 rAF 之间被拉长，
 * 首帧 `--mp` 直接从 0 跳到 0.73 —— 读起来就是「点了立刻弹出来」。
 * 所以在进场结束（layersIn）之后、用户点开之前就把内容挂上，展开只剩过渡本身。
 */
function preMountManagement() {
  if (managementMounted.value) return;
  const mount = () => {
    if (animationScope.disposed) return;
    managementMounted.value = true;
  };
  // 减少动态效果 / 没有 rAF：没有动画要保护，直接挂（同步，降级环境与测试里都确定）
  if (prefersReducedMotion() || typeof requestAnimationFrame !== "function") {
    mount();
    return;
  }
  animationScope.requestFrame(mount);
}

// 进场完成后预挂载（immediate 时 layersIn 还是 false，不会提前挂）
watch(layersIn, (on) => {
  if (on) preMountManagement();
});

/**
 * 展开管理区（可带落点）。不带落点时只是展开：管理区自己保活，现场不重置。
 * 顺序：**先把过渡跑起来**，再确保内容在场（正常路径内容已经预挂载，这一步是空操作）；
 * 只有极少数路径（深链在进场结束前就要求打开）才会在这里同步挂载。
 */
function requestManagement(view: PlanetTab | null, focusId: string | null = null) {
  requestView.value = view;
  requestFocusId.value = focusId;
  if (!managementMounted.value) {
    // 带落点时必须先有内容（落点要落到已挂载的组件上），这条路径不是逐帧采样对象
    managementMounted.value = true;
  }
  manage.setExpanded(true);
  requestSeq.value += 1;
}

/** 页面工具行的「管理 / 收起」：展开不清空现场，收起保留全部状态 */
function toggleManagement() {
  if (manage.expanded.value) {
    manage.setExpanded(false);
    return;
  }
  // 过渡先起跑（首帧从 0 开始），内容正常已预挂载；没挂上就在下一帧补挂，不抢首帧
  manage.setExpanded(true);
  if (!managementMounted.value) preMountManagement();
}

/** 页面工具行的「搜索」：展开管理区并打开搜索视图（搜索独立于当前标签页） */
function openSearch() {
  manage.setExpanded(true);
  if (!managementMounted.value) preMountManagement();
  searchTicket.value += 1;
}

/**
 * WebGL 降级卡的「打开话题列表」：走既有 request/intent 展开管理区并落到记忆标签页，
 * 再用独立 ticket 要求记忆页回到列表（不是切完标签页还停在旧详情）。
 *
 * 卡片本身在展开目标态生效时就被 v-if 撤下；焦点等管理区真的可见后，交给管理区暴露的
 * 局部方法落到列表搜索入口（见下方 managingActive 的交接），不在这里伪造。
 */
function openTopicList() {
  focusTopicListAfterExpand = true;
  requestManagement("topic", null);
  listTicket.value += 1;
}

/**
 * 降级入口的焦点交接：面板可见性跟的是进度态（进度 > 0 时管理区才 visibility:visible）。
 * 所以等 managingActive 真正变 true 后，再调用管理区暴露的局部方法把焦点交给列表搜索入口；
 * 期间用户又收起管理区（目标态变 false）就放弃，不把焦点抢回来。
 */
watch(managingActive, async (active) => {
  if (!active || !focusTopicListAfterExpand) return;
  focusTopicListAfterExpand = false;
  if (!managementOpen.value) return;
  await nextTick();
  if (animationScope.disposed) return;
  if (!managementOpen.value || !managingActive.value) return;
  managementRef.value?.focusTopicList?.();
});

// 目标态收起 = 这次降级入口的展开被取消：不再补交焦点（下次展开也不该被旧意图抢走）
watch(managementOpen, (isOpen) => {
  if (!isOpen) focusTopicListAfterExpand = false;
});

/**
 * 搜索已关闭（返回按钮 / Esc 同一条恢复链）：把焦点交还页面工具行里真实的搜索入口。
 * 这是「恢复焦点」的唯一落点，不在组件里伪造焦点。
 */
function onSearchClosed() {
  pageToolsRef.value?.focusSearch?.();
}

/** 话题结束/恢复后刷新星球侧的话题清单（展示窗口 pin 用得到）；失败不清空已有列表 */
async function refreshTopics() {
  try {
    const r = await api.listTopics();
    topics.value = r.topics;
  } catch {
    /* 刷新失败保持现状 */
  }
}
/* ---- 主题同步：utils/theme.ts 写 html[data-theme]，planet.setTheme 换 WebGL 配色 ---- */
/** 读取当前主题：tokens.css 依据 data-theme 切变量，缺省按 dark */
function readTheme(): "dark" | "light" {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

/** 场景是否已初始化（init 之后才有 scene/材质可换色，observer 回调前守卫） */
let planetReady = false;
let themeObserver: MutationObserver | null = null;

function applyPlanetTheme() {
  if (!planetReady) return;
  planet.setTheme(readTheme());
}

function startThemeObserver() {
  if (themeObserver) return;
  themeObserver = new MutationObserver(applyPlanetTheme);
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
}

function stopThemeObserver() {
  themeObserver?.disconnect();
  themeObserver = null;
}

/* ---- 右侧话题边栏：画布尺寸同步 + 开合后重对焦 ---- */
function startCanvasObserver() {
  if (typeof ResizeObserver === "undefined" || !canvasRef.value) return;
  canvasObserver = new ResizeObserver(() => {
    planet.resize();
    // 画布尺寸变了 = 布局可能刚从整窗切到球尺寸：
    // 球态下必须重新对齐入口尺度，否则会一直停在过渡帧算出来的小尺度上
    if (ballMode.value) syncBallWhenLaidOut();
  });
  canvasObserver.observe(canvasRef.value);
}

function stopCanvasObserver() {
  canvasObserver?.disconnect();
  canvasObserver = null;
}
onMounted(async () => {
  window.addEventListener("keydown", onKeydown);
  // 仅开发构建：给本地视觉验收脚本一个只读窗口快照（生产构建里这段不存在）。
  // 不改任何状态，也不暴露任何写入口。
  if (import.meta.env.DEV) {
    (window as unknown as Record<string, unknown>).__qioPlanetWindow = () => ({
      // 直接读渲染层与浏览会话：即使视图层状态没刷新，也能看出数据是否真的换了
      ids: planet.windowTopicIds(),
      refIds: windowTopicIds.value,
      visible: windowTopicIds.value.filter(Boolean).length,
      capacity: VISIBLE_CAPACITY,
      debug: planet.debugState(),
      session: browse.debugSnapshot(),
      sessionIds: browse.windowSlots().map((s) => s?.topic_id ?? null),
    });
    // 连续体诊断（只读）：验收脚本据此判断「小球尺度 → 全屏构图」是否真的连续
    (window as unknown as Record<string, unknown>).__qioPlanetStage = () => ({
      phase: planetContinuum.phase,
      k: stageStyle.value["--stage-k"] ?? null,
      tx: stageStyle.value["--stage-tx"] ?? null,
      ty: stageStyle.value["--stage-ty"] ?? null,
      sphere: planet.sphereScreenRect(),
      origin: planetContinuum.origin,
      target: planetContinuum.target,
      layers: layersIn.value,
      entered: entered.value,
      ball: ballMode.value,
      /** 当前选中的话题（展开后应当聚焦「目前在聊的那个话题」） */
      selected: planet.selectedTopicId.value,
      /**
       * 选中话题在**视口**里的投影锚点（标签就是按它定位的，标签自身有 46px 的 CSS 偏移）。
       * 给验收/探针用：判断「打开后当前话题有没有落在画布正中心」。
       */
      selectedLabel: selectedLabel.value,
      /** 演示倍率（1 = 真实时长；?planetdemo=N 时为 N） */
      demoSpeed: SPEED,
      debug: planet.debugState(),
    });
  }
  planet.init();
  // 一开始就接近最终构图：不再出现「远景小球 → 明显放大」这一段
  planet.primeCamera("planet");
  planetReady = true;
  applyPlanetTheme();
  startThemeObserver();
  startCanvasObserver();
  /**
   * 真实渲染就绪 → 入口小球可以让位给场景本体了。
   * WebGL 不可用（降级环境）时不置位：那时入口继续由 `PlanetOrb`（2D 压缩态）承担，
   * 不假装「这是同一个渲染」。
   */
  if (planet.webglOK.value) planetContinuum.ballLive = true;
  // 对话页常驻的小球状态：不打开也要渲染（缩在入口位置、慢速自转）
  if (!props.open) {
    syncBallWhenLaidOut();
    return;
  }
  await enterWithData();
});
/**
 * 「打开」时的数据与转场编排。
 *
 * 两种情况必须分开，否则要么慢、要么动画被吞：
 *
 * - **入口小球已经喂过数据**（对话页常驻小球，默认情况）：数据已经在场景里了，
 *   不该再等一次刷新 —— 先长大，长大**结束之后**再聚焦当前在聊的话题。
 *   实测：以前这一步会白等一次刷新，点击到开始长大要 1240ms、到场景接管 1891ms
 *   （设计值约 920ms）。顺带这样也正好是「放大后聚焦」的顺序。
 * - **没有球态数据**（首屏直接打开 / WebGL 不可用）：还是得先等数据与渲染就绪，
 *   否则数据装配会和长大抢主线程，动画一帧都画不出来（实测表现为星球直接跳到位）。
 */
async function enterWithData() {
  if (ballDataLoaded) {
    await runEnter();
    return;
  }
  const loading = loadData();
  await runEnter(loading);
  await loading;
}

/**
 * 复用同一个星球实例：关闭时不卸载（省掉每次重建 WebGL 场景的 1.5–3.4s 冷启动），
 * 由父级用 v-show 隐藏，`open` 变化时在这里重置状态。
 */
watch(
  // 同时盯 open 与 seq：收起动画中再次点入口时 open 一直是 true，
  // 只盯 open 会漏掉「打开状态下又打开一次」，界面就会停在上一次的收起状态里。
  () => [props.open, props.seq] as const,
  async ([isOpen], prev) => {
    if (!isOpen) {
      // 关掉不是「停止渲染」，而是回到入口小球状态（球态要一直活着）
      syncBallWhenLaidOut();
      return;
    }
    if (prev && prev[0] === isOpen && prev[1] === props.seq) return;
    await reopen();
  },
);

/** 再次打开：重置上一次的收尾状态，重新入场、重新按落点定位 */
async function reopen() {
  // 作废「进行中的收起」：它的续行还会写 closing 并 emit，必须让它认到已被取代
  closeEpoch += 1;
  // 收起期间发起的「转回朝向」补间也要停掉，否则它会继续转，和这一次展开打架
  planet.cancelAnimation();
  closing.value = false;
  settling.value = false;
  entered.value = false;
  layersIn.value = false;
  anchorError.value = "";
  anchorBusy.value = false;
  planet.setPaused(false);
  planet.primeCamera("planet"); // 回到接近最终构图，避免从上一帧残留位置开始
  await nextTick();
  if (animationScope.disposed) return;
  planet.resize(true); // 隐藏期间绘图缓冲可能被丢弃：强制重建一次
  await enterWithData();
}

/**
 * 进入编排（三阶段）。`entered` 管铺底、`stageStyle` 管体量、`layersIn` 管玻璃浮层，
 * 三者由同一份阶段状态与同一批时长令牌驱动 —— 不是三个各自计时的动画在赛跑。
 */
async function runEnter(dataReady?: Promise<unknown>) {
  if (animationScope.disposed) return;
  const epoch = beginOpen();
  continuumEpoch = epoch;
  /**
   * 记下「打开前的球体朝向」：收起时要把同一段旋转倒着走完
   * （用户要求：展开与收回都同时有旋转）。必须在这里 —— 紧接着的聚焦会转动球体。
   */
  planet.markReturnOrientation();
  entered.value = false;
  layersIn.value = false;
  curtainOn.value = false;
  stageArmed.value = false;
  planet.setReveal(0);
  /**
   * 立即可见：球态 → 展开态之间不能有「什么都没有」的一帧。
   *
   * 以前这里靠一个 180ms 的「激活阶段」过渡，结果打开变成两段（激活一段、长大一段）——
   * 用户实测反馈「进入星球时有两段动画」。现在同帧可见，激活段只在**冷路径**
   * （数据还没到）里真实存在，作为「小球等着内容」的停顿。
   */
  entered.value = true;
  // 顺序要紧：先等 `ball` / 尾段类撤掉（画布从「球大小」回到全屏尺寸），再重建绘图缓冲、
  // **再**量尺度。反过来的话会拿球大小的画布去算全屏构图，球会被算得很小。
  tailMode.value = false;
  await nextTick();
  if (!isAlive(epoch)) return;
  planet.resize(true);
  // 起点：把星球层摆到入口小球的位置与尺度 —— 此刻它看起来就是那枚小球
  alignStageToEntry(planetContinuum.origin);
  const expandMs = tokenMs("--mo-3-expand", OPEN_MS);
  /**
   * 冷路径（首次打开 / WebGL 刚就绪）：先等数据，**数据一到就转向当前话题**。
   *
   * 顺序很重要：这一步刻意放在「等下一帧 / 让过渡生效」之前 ——
   * 否则转向会被几帧的等待夹住，读起来就是「先长大、停一下、再回正」两段动作。
   */
  if (!ballDataLoaded && !prefersReducedMotion() && dataReady) {
    await Promise.race([dataReady.catch(() => {}), sleep(2500)]);
    if (!isAlive(epoch)) return;
    focusInitialTopic(expandMs);
  }
  // 等第一帧真正把「入口尺度」画出来，再打开过渡（见 stageArmed 的说明）
  const firstFrame = await animationScope.waitFrame();
  if (firstFrame === null || !isAlive(epoch)) return;
  stageArmed.value = true;
  await nextTick();
  if (!isAlive(epoch)) return;
  // 强制一次样式结算，把「过渡已经生效」固定在一次真实的 style resolution 上。
  // 不这样做的时候：WebGL 冷启动会阻塞主线程，浏览器可能把「类变化（过渡生效）」与
  // 「变量变化（scale 0.13 → 1）」合并成同一次结算 —— 过渡被跳过，星球直接跳到位。
  // 实测探针里出现过整段采样没有任何中间态（0.13 直接到 1.00）。
  if (stageRef.value) void getComputedStyle(stageRef.value).transitionDuration;
    /**
     * 落点聚焦：从这一刻开始转向「当前在聊的话题」，并且与长大用同一时长 ——
     * 两个动作同刻收束，读起来是一段连续动作（先长大、再回正就是两段，用户反馈过）。
     * 热路径（入口小球已经喂过数据）走到这里就直接转向，紧接着长大。
     */
    if (ballDataLoaded) focusInitialTopic(expandMs);
    // 主线程还在冷启动里的话，先等它缓过来（否则这一整段动画一帧都画不出来）
    if (!prefersReducedMotion()) {
      await waitForSmoothFrames(2, 400);
      if (!isAlive(epoch)) return;
    }
    // B 体量展开：同一个对象连续长大到全屏构图，信息密度 0 → 1
    advanceTo(epoch, "expanding");
    // 对话页与长大同时开始渐隐（同一刻、同一时长）
  curtainOn.value = true;
  stageStyle.value = { "--stage-tx": "0px", "--stage-ty": "0px", "--stage-k": "1" };
  trackRingWidth(expandMs);
  const revealOutcome = await revealRamp(0, 1, expandMs);
  if (revealOutcome === "cancelled" || !isAlive(epoch)) return;
  // C 场景接管：玻璃浮层进入，话题进入可交互密度
  advanceTo(epoch, "ready");
  layersIn.value = true;
}
onBeforeUnmount(() => {
  animationScope.dispose();
});
onUnmounted(() => {
  window.removeEventListener("keydown", onKeydown);
  if (import.meta.env.DEV) {
    delete (window as unknown as Record<string, unknown>).__qioPlanetWindow;
    delete (window as unknown as Record<string, unknown>).__qioPlanetStage;
  }
  stopThemeObserver();
  stopCanvasObserver();
  stopEntryWatch();
  /**
   * 离开对话页（去设置页 / 路由切换）必须把连续体收干净。
   *
   * 不做的后果（实测）：星球开着时切走，phase 停在 ready，PlanetDock 的 handedOff
   * 永远是 true —— `.dock.handed { opacity: 0; pointer-events: none }`，球看不见也点不到，
   * 而且没有任何路径能把它救回来。同一次调用还作废被打断的转场续行、把入口交回 2D 压缩态。
   */
  abandonContinuum();
});

/* ------------------------------------------------------------------
 * 模态对话框语义与焦点循环（#38 / 本组契约 §4.3，navigation 实现）
 *
 * 星球打开时盖住对话页，是事实上的模态层：根层必须暴露 role="dialog" +
 * aria-modal="true" + data-planet-overlay（conversation 据此给背景加 inert），
 * 键盘焦点不能跑回下层页面。球态（关闭常驻、只画入口小球）不是对话框，
 * 不能把整窗暴露成 dialog/aria-modal。
 * ------------------------------------------------------------------ */
const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

/** 星球内当前可用的焦点目标（排除 inert 子树 / aria-hidden / display:none / visibility:hidden）。 */
function focusablesInPlanet(): HTMLElement[] {
  const root = rootRef.value;
  if (!root) return [];
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.closest("[inert]")) return false;
    if (el.getAttribute("aria-hidden") === "true") return false;
    if (typeof getComputedStyle === "function") {
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return false;
    }
    return true;
  });
}

/** 打开时把初始焦点移入星球内第一个可用控件（没有可用控件时落在根层，Tab 仍能进入）。 */
function focusInitialPlanetControl(): void {
  const root = rootRef.value;
  if (!root) return;
  const first = focusablesInPlanet()[0];
  if (first) {
    /*
     * 打开星球是**程序性聚焦**，不是用户主动悬停/键盘聚焦：
     * 第一个可用控件是页面工具行的「全局搜索」图标按钮，它的 v-qio-tip 会在 focusin
     * 时立即弹出（键盘可达性规则）——于是每次从对话页点星球都会冒出「全局搜索」浮层。
     * 这里只抑制这一次初始聚焦触发的说明，下一帧立即恢复；真实悬停 / Tab 聚焦仍会出现。
     */
    suppressTip(first, true);
    first.focus();
    window.setTimeout(() => suppressTip(first, false), 0);
  } else {
    root.focus();
  }
}

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    void nextTick(() => {
      if (props.open) focusInitialPlanetControl();
    });
  },
  { flush: "post" },
);
onMounted(() => {
  if (props.open) void nextTick(() => focusInitialPlanetControl());
});

/** Tab / Shift+Tab 在星球内循环：最后一个回第一个，第一个 Shift+Tab 回最后一个。 */
function trapTabInPlanet(e: KeyboardEvent): void {
  const items = focusablesInPlanet();
  if (!items.length) {
    e.preventDefault();
    rootRef.value?.focus();
    return;
  }
  const active = document.activeElement as HTMLElement | null;
  const index = active ? items.indexOf(active) : -1;
  if (e.shiftKey) {
    if (index <= 0) {
      e.preventDefault();
      items[items.length - 1].focus();
    }
    return;
  }
  if (index === -1 || index === items.length - 1) {
    e.preventDefault();
    items[0].focus();
  }
}

function onKeydown(e: KeyboardEvent) {
  if (!props.open) return; // 已关闭但实例常驻：不能再响应 Esc / 焦点循环
  if (e.key === "Tab") {
    trapTabInPlanet(e);
    return;
  }
  if (e.key !== "Escape") return;
  // 中文输入法组字中：Esc 优先给输入法（取消候选），不拦截、不误关搜索
  if (e.isComposing || e.keyCode === 229) return;
  const t = e.target as HTMLElement | null;
  // 搜索视图内的 Esc 就是「退出搜索」，即使焦点在输入框里也归页面处理；
  // 其他输入框里的 Esc 仍留给控件自己（基线行为不变）。
  const inSearch = Boolean(t?.closest?.("[data-mp-search]"));
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT") && !inSearch) return;
  // 最上层优先：管理区是用户刚打开的一层，Esc 先退它，再按才收起整个星球。
  // 管理区内部还有一层（搜索 / 待处理 / 整理记录）：先退到进入前的标签页，再退整个管理区。
  if (managementOpen.value) {
    const handled = managementRef.value?.escapeLayer?.() ?? false;
    if (handled) {
      // 关搜索的焦点恢复由管理区的 search-closed 事件统一处理（返回按钮与 Esc 同一条链）
      return;
    }
    manage.setExpanded(false);
    return;
  }
  close();
}

async function loadData() {
  loadError.value = "";
  dataLoading.value = true;
  try {
    // 侧栏列表仍然走准确导航（List/Search 的职责），星球本体只取轻量概览 + 第一批窗口。
    const [t, overview] = await Promise.all([api.listTopics(), api.planetOverview()]);
    // 等待期间用户已发起关闭或页面已卸载：不再推进相机/加载详情
    if (isClosing.value || animationScope.disposed) return;
    topics.value = t.topics;
    const page = await api.planetBrowse({
      direction: "forward",
      count: VISIBLE_CAPACITY,
      current_topic_id: session.currentTopicId ?? null,
    });
    if (isClosing.value || animationScope.disposed) return;
    nextCursor = page.next_cursor;
    sessionSeed = page.seed;
    browse.setSequence(page.items);
    // 打开时的布局：在整个球面上随机铺开（同一会话种子可复现），
    // 之后随着旋转换进来的话题同样在背面随机落点（见 swap 时的 place）。
    browse.fill(
      performance.now(),
      spreadPositions(VISIBLE_CAPACITY, page.seed).map(
        (dir) => [dir.x, dir.y, dir.z] as [number, number, number],
      ),
    );
    // 起点话题必须能被看见：后端已经把它排在第一批首位；
    // 万一它不在这一批（话题刚被创建/被过滤），这里显式注入窗口。
    const anchorTopic = pickTopicSummary(overview.topics, session.currentTopicId);
    if (anchorTopic && !browse.windowSlots().some((item) => item?.topic_id === anchorTopic.topic_id)) {
      browse.pinTopic(anchorTopic);
    }
    planet.attachBrowse(browse, { seed: page.seed, onWindowChange: syncWindow });
    planet.setTopics([]);
    syncWindow();
    // 落点不在这里聚焦：展开路径要「长大 + 转到话题」同时进行（见 runEnter 的 B 阶段），
    // 在这里再聚焦一次会变成两段。重试路径自己补一次（见 retryLoad）。
  } catch (e) {
    if (isClosing.value || animationScope.disposed) return;
    loadError.value = "星球数据加载失败";
    loadErrorDetail.value = (e as Error).message;
  } finally {
    if (!animationScope.disposed) dataLoading.value = false;
  }
}

function pickTopicSummary(
  list: PlanetTopicSummary[],
  topicId: string | null | undefined,
): PlanetTopicSummary | null {
  if (!topicId) return null;
  return list.find((item) => item.topic_id === topicId) ?? null;
}

/**
 * 展示窗口变化后：同步可见话题、预取下一页、把选中态锁在窗口里。
 * 视觉连续性优先于严格数据顺序——这里的顺序不代表任何「相关性」。
 */
function syncWindow() {
  windowTopicIds.value = planet.windowTopicIds();
  if (!prefetching && browse.needsMore() && nextCursor) void prefetchMore();
}

async function prefetchMore() {
  if (prefetching || !nextCursor) return;
  prefetching = true;
  try {
    const page = await api.planetBrowse({
      cursor: nextCursor,
      direction: "forward",
      count: VISIBLE_CAPACITY,
      exclude: browse.windowSlots().filter(Boolean).map((item) => item!.topic_id),
      seed: sessionSeed,
    });
    if (animationScope.disposed) return;
    nextCursor = page.next_cursor;
    browse.appendSequence(page.items);
  } catch (e) {
    if (animationScope.disposed) return;
    // 预取失败不影响已经看到的窗口：下一次滚动会再试
    console.warn("[planet] 预取下一批话题失败：", e);
  } finally {
    prefetching = false;
  }
}

/**
 * 打开时的落点：起点没变就回到上次浏览的话题；起点明确变化则以起点为准。
 * 有落点时一次到位（相机已按最终构图预备，只做朝向收敛），不再「先总览再聚焦」。
 */
/**
 * 落点：起点没变就回到上次浏览的话题，起点明确变化则以起点为准。
 *
 * `duration` 由调用方给：展开时传**长大的时长**，让「长大」与「转到当前话题」
 * 同刻起、同刻止 —— 用户要的是一段连续动作，不是「先长大、再回正」两段。
 */
function focusInitialTopic(duration = OPEN_MS) {
  const anchorId = session.currentTopicId ?? null;
  const signature = anchorSignatureOf(anchorId, session.anchorFragmentId);
  const anchorChanged = planetSession.anchorSignature !== signature;
  planetSession.anchorSignature = signature;

  const browsed = planetSession.browsedTopicId;
  const has = (id: string | null) => Boolean(id) && browse.windowSlots().some((t) => t?.topic_id === id);
  /**
   * 打开时以**当前在聊的话题**为中心（用户实测要求：「打开前它不在最中心，就在打开的过程中转到中心」）。
   *
   * 这里原来是「起点没变就回到上次浏览的话题」—— 于是用户关掉星球前随手看过另一个话题，
   * 再打开时中心是那个「看过的话题」，当前在聊的话题反而留在旁边，看起来像「没有转正」。
   * 现在当前话题优先，浏览记忆只在**它不可见 / 压根没有当前话题**时兜底。
   */
  const target = has(anchorId) ? anchorId : !anchorChanged && has(browsed) ? browsed : anchorId;

    if (has(target)) {
      planet.selectedTopicId.value = target;
      browse.lock(target);
      planet.focusTopic(target!, [], { duration });
    } else {
      planet.go("planet", null, duration);
    }
  }
/** 首次数据加载失败后的重试：重新取数据，并补一次落点聚焦（展开路径才由 runEnter 负责） */
async function retryLoad() {
  loadError.value = "";
  await loadData();
  if (animationScope.disposed) return;
  if (!loadError.value) focusInitialTopic();
}

function selectTopic(topicId: string) {
  if (isClosing.value || stageMidScale.value) return;
  planet.selectedTopicId.value = topicId;
  ensureTopicInWindow(topicId);
  planet.focusTopic(topicId, []);
}

/**
 * 保证某个话题在展示窗口里（搜索命中 / 列表点击）。
 * 这正是 spec 第 24 条：搜索找到的话题「加入当前/下一组展示窗口」，
 * 而不是要求它本来就待在某个固定地点。
 */
function ensureTopicInWindow(topicId: string) {
  if (browse.windowSlots().some((item) => item?.topic_id === topicId)) return;
  const summary = topics.value.find((item) => item.topic_id === topicId);
  if (!summary) return;
  browse.pinTopic({
    topic_id: summary.topic_id,
    title: summary.title,
    fragment_count: summary.fragment_count,
    last_activity: summary.last_activity,
    summary_preview: summary.summary_preview,
  });
  planet.refreshWindow(performance.now());
  syncWindow();
}

/* ---- 画布交互：点击话题点 = 浏览这个项目（展开管理区 / 记忆页打开概览），不改起点 ---- */
function onCanvasClick(e: MouseEvent) {
  if (isClosing.value || stageMidScale.value) return;
  const focused = planet.handleClick(e.clientX, e.clientY);
  if (!focused) return;
  const id = planet.selectedTopicId.value;
  requestManagement("topic", null);
  focusedTopicId.value = id;
}

function onCanvasDblClick() {
  if (!isClosing.value && !stageMidScale.value) planet.go("planet");
}

watch(() => planet.selectedTopicId.value, (id) => {
  // 浏览记忆：重开星球时用它回到上次看的地方（见 planetSession 注释）
  if (id) planetSession.browsedTopicId = id;
  // 选中 = 正在查看：查看期间这个槽位不会被回收（spec 第 52 条）
  browse.lock(id ?? null);
});

/**
 * 继续讨论 / 从这里继续（契约 §5 保留能力）：**唯一**会改变对话起点的动作。
 * 浏览、搜索、切标签页都不经过这里。失败时不关闭星球、不改本地锚点：
 * 原因留在管理区里可见、可重试（绝不假装起点已经切好）。
 */
async function continueFrom(payload: { topicId: string; fragmentId: string | null; historic: boolean }) {
  if (isClosing.value || anchorBusy.value) return;
  const topicId = payload.topicId;
  const fragmentId = payload.fragmentId;
  anchorBusy.value = true;
  anchorError.value = "";
  try {
    /**
     * R16（契约 §14.2 / §14.8）：手动导航只经 store 的唯一动作入口。
     *
     * * 单飞串行：后点排队，真正发出时才取**新** base_nav_version；
     * * 显式 request_id：每次真实用户动作新 UUID，网络失败重试复用同一 id；
     * * 成功响应里的 position 由 acceptPositionState 整份接受（本页不再
     *   setAnchor/setAnchorAndSync 直接改业务导航）。
     *
     * R17-C（契约 §2.4）：一次点击只发**一个**导航命令 ——
     * 「进入话题最新位置」= enter_topic（fragment=null），
     * 「返回当前开放片段 / 选择历史片段」= continue_from_history + 该片段；
     * 不再先发独立的取消命令（后端在同一事务里清理不再适用的旧 registered 接续）。
     * 只浏览不经过这里，所以浏览不会取消用户已经做出的接续选择。
     */
    const result = await session.manualNavigation({
      kind: fragmentId ? "continue_from_history" : "enter_topic",
      topicId,
      fragmentId,
      historic: payload.historic,
    });
    if (animationScope.disposed) return;
    if (!result.ok) {
      anchorError.value = result.error ?? "切换失败，未切换话题";
      anchorBusy.value = false;
      return;
    }
  } catch (e) {
    if (animationScope.disposed) return;
    anchorError.value = `切换失败，未切换话题：${(e as Error).message}`;
    anchorBusy.value = false;
    return;
  }
  if (animationScope.disposed) return;
  anchorBusy.value = false;
  await close();
}

/**
 * 收缩的体量运动：从全屏构图收回**入口小球此刻的位置与尺度**。
 *
 * 为什么要分两段（并且尾段由脚本接管）：
 *
 * 星球层的缩小是用 CSS `transform: scale()` 缩放整层画布实现的，而画布内容在浏览器里
 * 是按它**自己的 CSS 尺寸**栅格化的 —— 整层缩到 0.14 倍时，1 设备像素宽的轮廓线只剩
 * 0.14 个设备像素，采样大部分落空，看起来就是**断续的点**（用户反馈过「缩小后的星球的
 * 轮廓全是像素」）。pilot（docs/release-phase4.md §10.5）量下来：真实动画里现状的
 * 「缩放整层」并不会被吃掉轮廓（与「缩放投影」对照组逐档相同）；只有画面被冻住、
 * 浏览器不再按动画尺度重新栅格化时才会出现断续。所以尾段这段不是为了修一个可见缺陷，
 * 而是**加固**：结构上保证最后一段不可能被降采样。
 *
 * 试过「把绘图缓冲改小」（`setPixelRatio` 缩小）—— 那条路更差，而且坑不只一个：
 * 画布内容是按它自己的 CSS 尺寸绘制的，缓冲小于 CSS 尺寸只会被放大；那次实验还顺手
 * 踩了环宽补偿的换算基准（缓冲一变，`uWidthScale` 该给多少也跟着变），截图里小球
 * 直接变成一圈圈粗环。两点都说明「改缓冲」不是抓手。
 *
 * 真正的 1:1 只有一个办法：让画布的 CSS 尺寸等于它在屏幕上的尺寸 ——
 * 也就是切成**入口小球那套布局**（`.planet-view.tail`，画布 `--ball-size`）。
 *
 * 但换布局会打断 CSS 过渡：直接在球布局里改坐标，等于让过渡从当前位置重起一段，
 * 曲线会在中途折一下（用户对「两段动画」很敏感）。所以尾段由这里接管：
 * ① 用当前 computed transform 算出球**此刻**的屏幕球心与半径（读的是过渡的真实插值，
 *    不是我们自己估的进度）；
 * ② 换布局，并把同一组屏幕几何写回球布局坐标（同一帧完成，中间不会漏出错位的一帧）；
 * ③ 之后每帧用**同一条令牌曲线** `--ease-3-settle` 推进到终点。
 * 视觉路径与原来的 CSS 过渡逐点相同（变换在 (tx,ty,k) 上是线性的），只是换了个坐标系统、
 * 换了个渲染分辨率。终点就是入口小球自己的几何，交接给球态时一帧都不用跳。
 *
 * 返回 false = 这次收尾已被新的打开取代，调用方必须放弃后续步骤。
 */
async function runCollapseMotion(epoch: number, continuum: number): Promise<boolean> {
  const target = planetContinuum.target;
  const collapseMs = tokenMs("--mo-3-collapse", FADE_MS);
  const easeMs = tokenMs("--mo-3-expand", OPEN_MS);
  const ease = easePointsFromCssValue(
    getComputedStyle(rootRef.value ?? document.documentElement).getPropertyValue("--ease-3-settle"),
    CSS_SETTLE_FALLBACK,
  );
  // 全屏构图下球体的布局几何：换布局前量一次，尾段换算屏幕几何要用
  const full = planet.sphereScreenRect();
  const frame = layoutOrigin(stageRef.value);
  /**
   * 与体量收缩**同刻开始**：把球转回「打开前的朝向」。
   *
   * 时长按夹角缩放、封顶在收起窗口（见 usePlanetScene.rotateBack），
   * 所以小角度轻轻转、大角度在窗口内转完，两者都与收缩同时收束。
   */
  planet.rotateBack(collapseMs);
  // 起点：把整层摆到入口（写目标值）。此刻的 CSS 过渡就是「从全屏构图收回入口」。
  alignStageToEntry(target);
  if (!target || !full || !Number.isFinite(full.radius) || full.radius <= 0) {
    // 量不到球体几何（WebGL 不可用 / 场景未就绪）：退化成整层淡出，不假装连续
    trackRingWidth(collapseMs);
    const completed = await sleep(collapseMs);
    return completed && !animationScope.disposed && epoch === closeEpoch && isCurrent(continuum);
  }

  const startCx = full.cx;
  const startCy = full.cy;
  const startR = full.radius;
  let t0 = 0;
  let switched = false;
  let ball: { cx: number; cy: number; radius: number } | null = null;

  const aborted = () => animationScope.disposed || epoch !== closeEpoch || !isCurrent(continuum);
  const nextFrame = () => animationScope.waitFrame();

  for (;;) {
    const now = await nextFrame();
    if (now === null || aborted()) return false;
    // 过渡是在这一帧的样式结算里开始的：用第一帧当起点，尾段的曲线相位就与它对齐
    if (t0 === 0) t0 = now;
    const x = easeMs > 0 ? (now - t0) / easeMs : 1;
    const p = Math.max(0, Math.min(1, evalCubicBezier(ease, Math.min(1, x))));

    if (!switched) {
      applyRingWidth();
      const cur = currentStageTransform();
      if (cur) {
        const radius = cur.k * startR;
        if (radius <= target.r * TAIL_SWITCH_RATIO) {
          // ① 记下此刻的屏幕几何（过渡的真实插值）
          const center = layoutToScreen(startCx, startCy, cur, frame);
          // ② 换布局，并把同一组屏幕几何写回球布局坐标
          tailMode.value = true;
          stageArmed.value = false;
          await nextTick(); // `.tail` 生效：画布盒子变成球自己的尺寸
          if (aborted()) return false;
          ball = planet.sphereScreenRect();
          switched = true;
          if (ball) {
            stageStyle.value = stageStyleForScreenGeometry({ ...center, r: radius }, ball);
          }
          applyRingWidth();
          /**
           * ② 等新坐标落到 DOM，**再**重建绘图缓冲补那一帧。
           *
           * 顺序很重要：环宽补偿现在是渲染前按「画布此刻的 rect / 布局宽度」现算的
           * （见 usePlanetScene.setRingScreenWidth）。如果在这一步之前就补帧，
           * 渲染器读到的还是旧变换（整层缩放 0.13），算出 12px 的环 —— 那一帧看起来
           * 就是「一块实心亮斑」，用户实测反馈的「缩小途中闪现」正是它。
           */
          await nextTick();
          if (aborted()) return false;
          planet.resize(true); // 重建绘图缓冲并补一帧：此时布局、变换、环宽三者一致
        }
      }
    } else if (ball) {
      // ③ 同一条曲线的剩余部分，在球布局坐标里继续走
      const r = startR + (target.r - startR) * p;
      const cx = startCx + (target.cx - startCx) * p;
      const cy = startCy + (target.cy - startCy) * p;
      stageStyle.value = stageStyleForScreenGeometry({ cx, cy, r }, ball);
      applyRingWidth();
    }

    if (now - t0 >= collapseMs) return true;
  }
}
/**
 * 收起（第四阶段：严格反向的连续体）。
 *
 * 1) 收势（`--mo-3-prepare`）：相机轻微后撤、玻璃浮层与面板收回、信息密度降到抽象态；
 * 2) 体量收缩（`--mo-3-collapse`）：同一个对象沿原路径缩回**此刻**入口所在的位置
 *    （悬浮球可能已被拖走或贴边半隐藏，所以终点在这里重新读取，不沿用打开时的坐标）；
 * 3) 交还：恢复常态阶段，悬浮球在同一位置接住它（小球一侧给一次极轻的「接收」反馈）。
 *
 * 关键点：全程**不做整体淡出**。整层淡出会退化成「Planet 直接消失」，
 * 而这里要的是「Planet 收拢成那枚小球」。背景铺底在收缩过程中淡出，
 * 让对话页在对象归位的同时回到眼前。
 * 减少动画时不走这三段，直接交还（但仍保留状态语义与焦点回收）。
 */
async function close() {
  if (animationScope.disposed || !props.open || closing.value || settling.value) return;
  // 捕获「这次关闭属于哪一次打开」：实例常驻后 props.seq 会被下一次打开改写，
  // 若不捕获，迟到的收尾回调会带上新序号、把刚打开的新层关掉。
  const seqAtClose = props.seq;
  const epoch = ++closeEpoch;
  /**
   * 管理区展开时：不要瞬间 applyProgress(0)（星球会从左侧管理位一帧跳回中央），
   * 而是让它沿自己的收起曲线与本次退出**同刻开始**归零——星球从左侧连续滑向入口小球。
   * 若用户是普通浏览态（progress 已是 0）则不会触发任何动画。
   */
  if (manage.progress.value > 0.0005) manage.setExpanded(false);
  if (prefersReducedMotion()) {
    closing.value = true;
    layersIn.value = false;
    planet.setReveal(0);
    resetContinuum();
    emit("close", seqAtClose);
    return;
  }
  // 连续体阶段：先降低密度与浮层，再收缩体量
  const continuum = beginClose();
  continuumEpoch = continuum;
  settling.value = true;
  layersIn.value = false;
  const prepareMs = tokenMs("--mo-3-prepare", SETTLE_MS);
  /**
   * 收势阶段把密度降到**球态的那一档**（而不是几乎清零）。
   *
   * 这里必须与球态用同一个值：否则收起的最后一帧和静止的小球长得不一样 ——
   * 实测过「收缩结束设 0.12、球态 0.55」，回到对话页的瞬间话题点与网格会突然冒出来，
   * 用户看到的就是「最后一帧与缩小状态完全不同」。
   */
  planet.setReveal(BALL_REVEAL);
  /**
   * 收势阶段**不动相机**。
   *
   * 以前这里有一记 `pullBack(0.45)`（相机轻微后撤）—— 那是旧编排（收势 + 整层淡出）的遗留物。
   * 现在退出是「同一个对象收拢回入口」，相机后撤只会让球体先缩小一次，
   * 接着星球层再缩回小球：用户实测反馈「收起有两段动画，一段先缩小一点，第二段才缩回小星球」。
   * 探针量化过：收势期间球体屏幕半径漂移 16.7%，拆掉后为 0。
   * 收势阶段该发生的只有：玻璃浮层退场、信息密度回到抽象态、对话页开始渐显。
   */
  const prepared = await sleep(prepareMs);
  // 收势期间用户又打开了或页面已卸载：放弃这次收尾
  if (!prepared || animationScope.disposed) return;
  if (epoch !== closeEpoch) return;
  if (!isCurrent(continuum)) return;
  // 体量收缩：终点是入口**此刻**的几何
  advanceTo(continuum, "returning");
  // 同样先等渲染缓过来：收缩被主线程阻塞吞掉的话，用户看到的是「星球直接消失」
  // 收起路径的上限刻意短（250ms）：退出是用户主动动作，宁可少一点动画也不能让它变慢。
  await waitForSmoothFrames(2, 250);
  if (animationScope.disposed || epoch !== closeEpoch || !isCurrent(continuum)) return;
  // 对话页与收拢同时开始重新显出来（同一刻、同一时长）
  curtainOn.value = false;
  const settled = await runCollapseMotion(epoch, continuum);
  if (!settled || animationScope.disposed) return;
  // 尾段结束时管理收起的曲线可能还差最后一两帧：归零，保证小球落在入口正中。
  manage.applyProgress(0);
  closing.value = true;
  resetContinuum(continuum);
  emit("close", seqAtClose);
}
</script>


<template>
  <div
    ref="rootRef"
    class="planet-view"
    :role="open ? 'dialog' : undefined"
    :aria-modal="open ? 'true' : undefined"
    :aria-label="open ? '话题星球' : undefined"
    :aria-hidden="open ? undefined : 'true'"
    :tabindex="open ? -1 : undefined"
    :data-planet-overlay="open ? '' : undefined"
    :inert="open ? undefined : true"
    :class="{ entered, closing, settling, layers: layersIn, armed: stageArmed, curtain: curtainOn, ball: ballMode, tail: tailMode, managing: managingActive, stacked }"
    :style="[demoStyle, ballMode ? { opacity: String(ballOpacity) } : null]"
    :data-tab="manageTab"
    :data-view="manageView"
  >
    <!-- 内容区域（契约 §3.1）：位于全局栏下方。星球层与管理区都在这层里，
         所以管理区永远在全局栏下面展开；layoutOrigin 的 offsetParent 链会加回
         「透明留白 + 标题条」的实际底边（--chrome-top），不是从窗口客户区顶算。
         星球层铺满整个内容区且**尺寸不随管理区变化**（画布不 resize → 球体直径绝对不变），
         管理展开只把画布整体左移半个画布宽：球心从「内容宽/2」连续移到 0，只剩右半球可见。 -->
    <div ref="contentRef" class="planet-content" v-qio-scrollbar data-scroll="planet-content">
      <div
        ref="stageRef"
        class="planet-stage"
        :style="stageStyle"
        :data-stage-k="stageStyle['--stage-k'] ?? '1'"
      >
        <canvas
          ref="canvasRef"
          class="planet-canvas"
          :class="{ hovering: hoverTopicId }"
          @click="onCanvasClick"
          @dblclick="onCanvasDblClick"
        ></canvas>
      </div>
      <aside class="panel" :inert="!managementOpen || undefined">
        <div class="panel-inner">
          <ManagementArea
            v-if="managementMounted"
            ref="managementRef"
            :open="managementOpen"
            :request-view="requestView"
            :request-focus-id="requestFocusId"
            :request-seq="requestSeq"
            :search-ticket="searchTicket"
            :focused-topic-id="focusedTopicId"
            :continue-busy="anchorBusy"
            :continue-error="anchorError"
            :list-ticket="listTicket"
            @close="manage.setExpanded(false)"
            @state="onManageState"
            @topic-select="selectTopic"
            @continue="continueFrom"
            @return-to-chat="close"
            @search-closed="onSearchClosed"
            @topics-changed="refreshTopics"
          />
        </div>
      </aside>
      <!-- 页面工具行：内容区域右上角的一行克制入口（搜索 + 管理，带真实未处理数量角标）。
           它跟着内容层一起滚动/裁切，不会盖住管理区内容。 -->
      <PageTools
        ref="pageToolsRef"
        class="page-tools-layer"
        :expanded="managementOpen"
        :pending-count="pendingStore.count"
        @search="openSearch"
        @toggle-manage="toggleManagement"
      />
    </div>

    <!-- 指向话题点时显示简短名称：只显示当前指到的那一个，不让标签常驻遮挡 -->
    <div v-if="hoverLabel" class="topic-hint qio-glass qio-glass--chip" :style="hoverLabelStyle">{{ hoverLabel.title }}</div>
    <!-- 选中话题的名称常驻（悬停其它点时让位给悬停标签） -->
    <div v-else-if="selectedLabel" class="topic-hint selected qio-glass qio-glass--chip" :style="selectedLabelStyle">{{ selectedLabel.title }}</div>
    <button
      class="close-btn qio-glass qio-glass--chip"
      type="button"
      :disabled="closing || settling"
      aria-label="收起星球，回到对话"
      @click="close"
    >
      <template v-if="closing || settling">收起中…</template>
      <template v-else><QIcon name="close" :size="13" /> 收起星球</template>
    </button>
    <!-- 图形诊断只在开发者模式出现：正常模式保持「像产品，不像 debugger」 -->
    <div v-if="ui.developerMode" class="hud mono qio-glass qio-glass--chip">
      <span v-if="webglOK">WebGL · {{ fpsText }} fps · 视角: {{ cameraStateText }}</span>
      <span v-else>WebGL 不可用</span>
    </div>
    <!-- WebGL 不可用时不白屏/黑屏：给一段可读的降级说明，并给一个可点的真实入口 -->
    <!-- 只有星球真正打开、且管理区确实收起时才显示这段说明：
         球态（关着星球）下它压在对话页上（实测截图 planet-70-webgl-fallback）；
         管理区一打开就从目标态撤下整张卡，收起动画跑完后再回来（见 webglFallbackVisible）。 -->
    <div v-if="webglFallbackVisible" class="webgl-fallback" role="alert">
      <div class="wf-card qio-card">
        <div class="wf-title serif">无法启用 3D 星球</div>
        <p class="wf-text">
          当前环境不支持 WebGL（或显卡驱动不可用），所以球面视图用不了。
          话题数据不受影响：打开话题列表仍然可以查看话题、片段原文、知识与实体。
        </p>
        <button class="qio-btn wf-action" type="button" data-mp-fallback-topic-list @click="openTopicList">
          打开话题列表
        </button>
      </div>
    </div>
    <!-- 首次数据加载失败：说明 + 重试，不拿空球冒充完整内容 -->
    <div v-if="loadError" class="load-error qio-glass" role="alert">
      <span class="le-text">{{ loadError }}</span>
      <!-- 技术细节折叠：不在第一眼出现，但一眼可展开（不是删掉） -->
      <details v-if="loadErrorDetail" class="le-detail">
        <summary>技术详情</summary>
        <span class="mono">{{ loadErrorDetail }}</span>
      </details>
      <button class="qio-btn" type="button" @click="retryLoad">重试</button>
    </div>
    <!-- 首次加载中：入口已经响应，长等待要有明确状态 -->
    <div v-else-if="dataLoading" class="planet-loading qio-glass qio-glass--chip" role="status">正在加载话题…</div>
  </div>
</template>

<style scoped>
.planet-view {
  position: fixed; inset: 0; z-index: 50; display: flex;
  /* 不用 overflow:hidden：它仍然建立滚动容器，程序性滚动（scrollIntoView / focus）
     能把整层左右推动 —— 星球舞台带着 transform 缩放/位移，正是「真的能横向滚」的来源。
     overflow:clip 在视觉上同样裁切，但**不建立滚动容器**，因此横向滚动能力彻底不存在
     （验收硬条件：不是「藏起滚动条但内容还在左右滚」）。 */
  overflow: clip;
  /* 只画在可见圆角窗内：planet-view 是 fixed 层，surface 的 overflow 裁不到它；
     用 clip-path 而不是改 inset —— 星球转场数学用 offsetParent 链算布局坐标，
     保持 inset:0 让链上的原点与 0.3.1 一致（球态/展开/收起对齐零风险）。 */
  clip-path: inset(var(--window-frame-inset) round var(--window-radius));
  /* 入口小球自己的画布尺寸。球态（.ball）与收缩尾段（.tail）共用同一个值。
     2026-10-27：入口改成「与输入胶囊等高」的球（对话页星球入口直径 = --composer-pill-h = 54px）。
     球体在画布高度里占 88.7%（固定 FOV），所以画布 = 54 / 0.887 ≈ 61px，
     这样打开/收起那一帧的「入口尺度」scale ≈ 1.000（不会降采样也不会放大）。 */
  --ball-size: 61px;
  /* 管理区目标宽度（契约 §3.3）：与脚本里的 manageWidthFor 是同一份计算 */
  --mp-w: clamp(380px, 46vw, 640px);
  /* 背景必须透明的：盖住对话页的只有 ::before 那层铺底。 */
  background: transparent;
  /* 默认不可见：只有两种状态允许出现在屏幕上 —— 球态（入口小球）或已经进入的星球层。 */
  opacity: 0;
  /* 关闭后常驻的渲染层不能拦对话页的点击：只有真正进入（.entered）才允许命中；
     球态与关闭态一律穿透（球态另有规则，见下）。 */
  pointer-events: none;
  transition: opacity var(--dur-exit) var(--ease-1-out);
}
.planet-view.ball,
.planet-view.entered { opacity: 1; }
/* 进入后才接收指针事件；球态 / 关闭态保持穿透（后者还要配合根层 inert 不接收焦点） */
.planet-view.entered { pointer-events: auto; }
/* ---- 球态（对话页常驻的入口小球）---- */
.planet-view.ball {
  z-index: 10;
  pointer-events: none;
  background: transparent;
}
.planet-view.ball .planet-stage {
  align-items: center;
  justify-content: center;
}
.planet-view.ball .planet-canvas {
  flex: none;
  width: var(--ball-size);
  height: var(--ball-size);
}
.planet-view.ball .planet-stage {
  transition: none;
  will-change: auto;
}
/* 球态：管理区与页面工具行一律不出现（它们属于展开后的星球页） */
.planet-view.ball .panel,
.planet-view.ball .page-tools-layer { display: none; }
/* 铺底：与对话页共用 --app-backdrop 的页面渐变，A 阶段淡入、收缩时淡出 */
.planet-view::before {
  content: ""; position: absolute; inset: 0; z-index: 1;
  /* 与 QIO 对话页共用同一套页面铺底（用户 2026-11-24 要求记忆星球界面背景同色）。 */
  background: var(--app-backdrop);
  opacity: 0;
  transition: opacity var(--mo-3-expand) var(--ease-3-settle);
}
.planet-view.curtain::before { opacity: 1; }
.planet-view.settling::before { transition: opacity var(--mo-3-collapse) var(--ease-3-out); }

/* ======================================================================
   内容区域（契约 §3.1）：位于全局栏下方
   ====================================================================== */
.planet-content {
  position: absolute;
  /* 内容层落在可见内容区内：留白内不排版任何控件（planet-view 本身仍 fixed inset:0，
     保证星球转场用 offsetParent 链算出的布局原点=视口原点，球态/转场对齐不受影响）。
     #36/#75：顶边必须是「透明留白 + 标题条」的组合令牌 --chrome-top，而不是裸的
     --titlebar-height —— 后者从客户区顶算，会把内容（含管理区导航/页面工具行）
     塞进窗口层（WindowChrome，z-index 240）底下，按钮上半截点不到。 */
  inset: var(--chrome-top) var(--window-frame-inset) var(--window-frame-inset) var(--window-frame-inset);
  display: flex;
  flex-direction: column;
  /* 默认浏览态**不裁切**：球顶弧可以像基线一样伸到全局栏后面，美术与基线一致。
     裁切只在管理展开时打开（见下面的 .managing 规则）。 */
  overflow: visible;
  min-width: 0;
}
/* 星球层：铺满整个内容区（绝对定位、尺寸不随管理区变化 → 画布不 resize、球体直径不变）。
   transform-origin 在 (0,0)，位移与尺度由脚本按入口小球的实时几何算出（见 alignStageToEntry）。 */
.planet-stage {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: flex;
  flex-direction: column;
  min-width: 0;
  transform-origin: 0 0;
  transform: translate3d(var(--stage-tx, 0px), var(--stage-ty, 0px), 0) scale(var(--stage-k, 1));
  /* 过渡在 .armed 之后才生效：先把入口尺度无过渡地落位 */
  transition: none;
  /* 只在转场期间提升合成层；常驻 will-change 会白占显存 */
  will-change: transform;
}
.planet-view.armed .planet-stage {
  transition: transform var(--mo-3-expand) var(--ease-3-settle);
}
/* 收缩尾段：换成入口小球那套布局（画布 = 球自己的尺寸、居中），体量由脚本每帧写入 */
.planet-view.tail .planet-stage {
  align-items: center;
  justify-content: center;
  transition: none;
}
.planet-view.tail .planet-canvas {
  flex: none;
  width: var(--ball-size);
  height: var(--ball-size);
}
.planet-view.layers .planet-stage { will-change: auto; }
.planet-view.closing { opacity: 0; }
.planet-view.closing { pointer-events: none; }
.planet-view.settling { pointer-events: none; }
.planet-canvas {
  flex: 1 1 auto;
  min-width: 0;
  width: 100%;
  height: 100%;
  cursor: grab;
  /* 管理展开：整块画布左移自身宽度的 50% —— 球心从「内容宽/2」连续移到 0。
     画布尺寸全程不变，所以球体半径、轮廓与融环都不变，看到的是**完整的右半球**；
     左半球由视口左边缘自然裁掉（不是遮挡、不是缩小）。 */
  transform: translate3d(calc(var(--mp, 0) * -50%), 0, 0);
}
.planet-canvas.hovering { cursor: pointer; }
/* 管理态：场景在内容区边界裁切（只露右半球靠的是裁切边界，不是遮挡） */
.planet-view.managing .planet-content { overflow: clip; }
.planet-view.managing .planet-stage { overflow: clip; }

/* ======================================================================
   管理区：右侧按 --mp 展开（绝对定位，不挤压画布）
   ====================================================================== */
.panel {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  z-index: 3;
  /* 宽度固定、只做 transform 滑入：逐帧改宽度会每帧触发布局（640px 里 25 行列表反复重排），
     收起曲线因此在 t≈161–249ms 出现 0.988 → 0.725 的跳变（Lead 逐帧实测）。
     现在转场只剩合成（transform），--mp 仍是唯一进度来源。 */
  width: var(--mp-w);
  transform: translateX(calc((1 - var(--mp, 0)) * 100%));
  min-width: 0;
  background: var(--bg-panel);
  border-left: 1px solid transparent;
  /* 布局容器不承担滚动：内容被裁掉，且不建立可被程序性滚动的容器 */
  overflow: clip;
  /* 收起时用 visibility 保证它不再接收焦点；管理态（进度 > 0）可见，
     所以收起过程中面板是**滑出去**的，不是第一帧消失 */
  visibility: hidden;
  transition: border-color var(--dur-panel) var(--ease-out);
}
.planet-view.managing .panel {
  visibility: visible;
  border-left-color: var(--border-subtle);
}
/* 内层固定成目标宽度：展开过程中内容不重排（被 .panel 的裁切滑出来） */
.panel-inner {
  width: var(--mp-w);
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  overflow: clip;
}
/*
 * 面板正文里的一切文本都可能带长话题名 / 长 ID / 长路径。
 * 「内容宽度不超过容器」才是横向不滚动的**根因修复**（不是靠 hidden/clip 藏起来）。
 */
.panel-inner :where(p, li, dd, dt, span, a, code, strong, em, label, h2, h3, h4, summary, pre) {
  overflow-wrap: anywhere;
}
.panel-inner :where(ul, ol, dl, .detail, .topic-list, .epanel, .kpanel) {
  min-width: 0;
}

/* ======================================================================
   窄窗口：星球在上、管理内容在下（契约 §3.4）
   判定在脚本里（内容宽 ≥ 1024 且管理区左侧容得下「球体半径 × 1.15」才左右排布），
   所以这里用 .stacked 类而不是纯媒体查询 —— 球体半径会随聚焦距离变。
   ====================================================================== */
.planet-view.managing.stacked .planet-content {
  flex-direction: column;
  overflow-y: auto;
  overflow-x: clip;
  overscroll-behavior: contain;
}
.planet-view.managing.stacked .planet-stage {
  position: relative;
  inset: auto;
  flex: 0 0 auto;
  width: 100%;
  height: clamp(240px, 40vh, 360px);
  min-height: 0;
}
.planet-view.managing.stacked .planet-canvas { transform: none; }
.planet-view.managing.stacked .panel {
  position: relative;
  inset: auto;
  flex: 0 0 auto;
  width: 100%;
  transform: none;
  height: auto;
  /* 窄窗下面板接管整块下半区：给一个最小高度，管理内容短时也不留一块「没铺满」的空白底 */
  min-height: clamp(260px, 52vh, 560px);
  border-left: none;
  border-top: 1px solid var(--border-subtle);
  overflow: visible;
}
.planet-view.managing.stacked .panel-inner {
  width: 100%;
  height: auto;
  min-height: 0;
  overflow: visible;
}
.planet-view.managing.stacked .page-tools-layer { right: 14px; }

/* ======================================================================
   页面工具行：内容区域右上角（管理区展开时随 --mp 左移让开）
   ====================================================================== */
.page-tools-layer {
  position: absolute;
  top: 10px;
  right: 14px;
  z-index: 4;
  opacity: 0;
  /* 让开管理区的位移同样只用 transform（right 每帧变化也是布局） */
  transform: translateX(calc(var(--mp, 0) * -1 * var(--mp-w)));
  /* C 阶段才进入：它属于「场景接管」之后的信息层。
     只过渡透明度：transform 由 --mp 逐帧驱动，不能再叠一层过渡（会拖尾） */
  transition: opacity var(--mo-3-settle) var(--ease-3-out);
}
.planet-view.layers .page-tools-layer { opacity: 1; }
/* 上下排布时管理区在下半区，工具行不左移 */
.planet-view.stacked .page-tools-layer { transform: none; }

.close-btn {
  /* 让开自定义标题条（窗口层，比这里的 60 高）：否则条会盖住按钮上半截，
     用户点上去只看到「没反应」。
     #36：标题条的实际底边是 --chrome-top（含前面 28px 透明留白），左边距也必须加回
     留白（--window-frame-inset），否则按钮左边落在透明留白带里、上沿被顶部拖动区吃掉。 */
  position: absolute;
  top: calc(var(--chrome-top) + 14px);
  left: calc(var(--window-frame-inset) + 14px);
  z-index: 60;
  color: var(--text-strong);
  font-family: var(--sans);
  font-size: var(--fs-sm);
  cursor: pointer;
  /* C 阶段才进入：浮层属于「场景接管」之后的信息层 */
  opacity: 0;
  transform: translateY(calc(var(--shift-2) * -1));
  transition: opacity var(--mo-3-settle) var(--ease-3-out), transform var(--mo-3-settle) var(--ease-3-out),
    border-color var(--dur-fast) var(--ease-1), color var(--dur-fast) var(--ease-1);
}
.planet-view.layers .close-btn { opacity: 1; transform: none; }
.close-btn:hover { border-color: var(--accent); color: var(--accent); }
.close-btn:disabled { opacity: 0.6; cursor: default; }
.hud {
  /* #36：与可见内容区同源，不落进透明留白带 */
  position: absolute; bottom: calc(var(--window-frame-inset) + 14px);
  left: calc(var(--window-frame-inset) + 14px); font-size: 12px; color: var(--text-muted);
  padding: 6px 12px;
}
/* 本页圆角统一 14px（本轮需求）：这几个浮层复用共享的 .qio-glass--chip
   （全局已按用户要求恢复胶囊形），在本页按页覆盖回 14px —— 只影响记忆星球页，
   不改其它页面/组件。别再删掉这段，否则本页的提示浮层会变回胶囊。 */
.topic-hint,
.close-btn,
.hud,
.planet-loading {
  border-radius: var(--qio-ui-radius);
}
.webgl-fallback {
  /* 与 .planet-content 同源：落在可见内容区（标题条之下、圆角窗之内），
     不再用整窗 inset —— 否则卡片（尤其窄窗上下排布时）上半截会顶进标题条被裁掉。 */
  position: absolute;
  inset: var(--chrome-top) var(--window-frame-inset) var(--window-frame-inset) var(--window-frame-inset);
  /* 必须压在画布之上（.planet-stage 是 z-index: 2）：
     否则这段说明虽然存在、也有底色，但会被画布盖住，屏幕上什么都看不到。 */
  z-index: 60;
  display: flex; align-items: center; justify-content: center; padding: 0 24px;
  /* 降级说明整块不拦星球/管理区的点击；只有它自己那颗真实按钮允许命中。 */
  pointer-events: none;
}
/* 管理区展开时降级卡已被 v-if 撤下（见 webglFallbackVisible）。这里保留让位规则作防御：
   若卡片将来重新出现在管理态，也只占星球侧（左半边 / 上方星球区），绝不盖住已展开的管理内容。 */
.planet-view.managing:not(.stacked) .webgl-fallback {
  right: calc(var(--window-frame-inset) + var(--mp-w));
}
.planet-view.managing.stacked .webgl-fallback {
  inset: var(--chrome-top) var(--window-frame-inset) auto var(--window-frame-inset);
  height: clamp(240px, 40vh, 360px);
}
/* 说明自己是一块有底色的卡片：不透明底 + 内边距 + 阴影。
   之前它只是一段裸文字，直接叠在对话内容上，看起来像界面坏了。 */
.webgl-fallback .wf-card {
  display: flex; flex-direction: column; align-items: center; gap: 10px; text-align: center;
  max-width: 440px; padding: 22px 24px; border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated); border: 1px solid var(--border-subtle);
  box-shadow: var(--shadow-2);
  /* 卡片本身不命中：只有下面的动作按钮可点，其余点击穿透到星球/对话页 */
  pointer-events: none;
}
.webgl-fallback .wf-title { font-size: 19px; color: var(--text-strong); }
.webgl-fallback .wf-text { font-size: 13px; color: var(--text-secondary); line-height: 1.75; }
/* 降级卡里唯一可交互的局部：真实入口，键盘可达 */
.webgl-fallback .wf-action { pointer-events: auto; }
.load-error {
  /* #36：标题条实际底边用 --chrome-top；宽度按可见内容区收，不按整个客户区 */
  position: absolute; top: calc(var(--chrome-top) + 14px); left: 50%; transform: translateX(-50%);
  z-index: 61; display: flex; align-items: center; gap: 10px;
  max-width: min(560px, calc(100vw - 2 * var(--window-frame-inset) - 200px));
  padding: 8px 12px; border-radius: var(--qio-ui-radius);
  /* 危险色调通过玻璃自己的令牌表达：直接写 border-color 会覆盖掉左右冷暖边，
     把「透明介质」压成一块普通描边色块（实测：两边颜色变成完全相同的红）。 */
  --glass-border: var(--border-danger);
  --glass-tint-warm: var(--danger-soft);
  --glass-tint-cool: var(--border-danger);
  color: var(--danger);
  font-size: 12.5px;
}
.load-error .le-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 技术详情：默认折叠，展开后是小字等宽（永远不该大过内容字号） */
.load-error .le-detail,
.detail-error .err-detail { font-size: var(--fs-tech); color: var(--text-muted); }
.load-error .le-detail summary,
.detail-error .err-detail summary {
  cursor: pointer; color: var(--text-muted); list-style: none;
}
.load-error .le-detail summary::-webkit-details-marker,
.detail-error .err-detail summary::-webkit-details-marker { display: none; }
.load-error .le-detail[open] > span,
.detail-error .err-detail[open] > span {
  display: block; margin-top: 2px; color: var(--text-secondary); overflow-wrap: anywhere;
}
.planet-loading {
  position: absolute; top: calc(var(--chrome-top) + 14px); left: 50%; transform: translateX(-50%); z-index: 61;
  padding: 8px 14px; border-radius: var(--qio-ui-radius); font-size: 12.5px;
  color: var(--text-secondary);
}
/* 悬停标签：跟随指针，避开指针本身；不可交互，不抢焦点 */
.topic-hint {
  position: absolute; z-index: 58; transform: translate(14px, -50%);
  max-width: 240px; padding: 3px 9px; border-radius: var(--qio-ui-radius);
  font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  color: var(--text-strong);
  pointer-events: none;
}
/* 选中话题的名称：与「已选中」状态同一套强调色，和悬停标签区分开 */
.topic-hint.selected {
  /* 选中点外面有选中环，标签再往外让一点，避免压在环上 */
  transform: translate(46px, -50%);
  border-color: var(--accent);
  color: var(--accent);
}
</style>
