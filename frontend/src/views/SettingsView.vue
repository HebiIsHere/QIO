<script setup lang="ts">
/**
 * 设置页外壳（五类：常规 / 模型与服务 / 记忆与整理 / 工具与权限 / 关于与更新）。
 *
 * 三件事只在这里做：
 * 1. 导航位置：宽窗左侧竖排、窄窗顶部标签页 —— **只换导航容器布局**，
 *    内容用同一份 DOM（各分区一直挂载，仅 v-show 切换），宽窄切换不重建表单、
 *    不丢滚动位置/展开状态/未保存草稿。
 * 2. 搜索定位：点结果 → 切分类 → 展开折叠组 → 滚动并短暂高亮；
 *    关键词与结果位置在返回搜索面板时保留。
 * 3. 单一滚动视口：整个设置页只有这一层纵向滚动（导航 sticky，内容不再各自滚动）。
 *
 * 不画自己的标题栏：顶部全局栏由 App 的 WindowChrome 提供（§3）；
 * 只有导航区里的一个紧凑「返回对话」图标按钮。
 *
 * 离开设置页：不自动保存、不弹询问、不发额外写请求；未保存草稿随组件卸载丢弃（§5）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import router, { settingsReturnPath } from "../router";
import { useUiStore } from "../stores/ui";
import { vQioScrollbar } from "../composables/useQioScrollbars";
import { contentViewport } from "../utils/windowFrame";
import "../styles/settings.css";
// 视觉修复（2026-10-28）：去掉常规态灰底与药丸描边。只作用于 .qio-settings，
// 其它页面与共享原语的默认样式不受影响；详见该文件头部说明。
import "../styles/settings-surface.css";
import {
  SETTINGS_CATEGORIES,
  SETTINGS_CATEGORY_IDS,
  type SettingsCategoryId,
} from "./settings/types";
import SettingsNav from "./settings/shell/SettingsNav.vue";
import SettingsSearchPanel from "./settings/shell/SettingsSearchPanel.vue";
import { SETTINGS_SEARCH_INDEX, type SettingsSearchEntry } from "./settings/searchIndex";
import {
  requestSettingsReveal,
  clearSettingsReveal,
  settingsReveal,
  type RevealRequest,
} from "./settings/reveal";
import { resetEffectiveFacts } from "./settings/effectiveFacts";
import { resetModelFacts } from "./settings/modelFacts";
import RegularSection from "./settings/sections/RegularSection.vue";
import ModelServicesSection from "./settings/sections/ModelServicesSection.vue";
import MemorySection from "./settings/sections/MemorySection.vue";
import ToolsSection from "./settings/sections/ToolsSection.vue";
import AboutSection from "./settings/sections/AboutSection.vue";

const ui = useUiStore();

/* ---------------- 分类 ---------------- */
function isCategoryId(value: unknown): value is SettingsCategoryId {
  return SETTINGS_CATEGORY_IDS.includes(value as SettingsCategoryId);
}
/** 旧调用方写过的 cred/model 已并入「模型与服务」，不能回落到「常规」。 */
const LEGACY_CATEGORY_ALIASES: Record<string, SettingsCategoryId> = {
  cred: "models",
  model: "models",
};
function normalizeCategory(value: unknown): SettingsCategoryId | null {
  if (isCategoryId(value)) return value;
  if (typeof value === "string" && value in LEGACY_CATEGORY_ALIASES) {
    return LEGACY_CATEGORY_ALIASES[value];
  }
  return null;
}
const activeCategory = ref<SettingsCategoryId>(normalizeCategory(ui.settingsSection) ?? "regular");
watch(activeCategory, (value) => {
  ui.settingsSection = value;
});

/* ---------------- 宽窄：只切导航布局 ---------------- */
/** 900px 左右：再窄左侧竖排就会挤掉内容列（设计约定「窄窗导航移到顶部」）。 */
const NARROW_MAX_WIDTH = 900;
const narrow = ref(false);
function syncViewport(): void {
  if (typeof window === "undefined") return;
  narrow.value = contentViewport().width <= NARROW_MAX_WIDTH;
}

/* ---------------- 搜索 ---------------- */
const rootRef = ref<HTMLElement | null>(null);
const panelsRef = ref<HTMLElement | null>(null);
const searchPanelRef = ref<InstanceType<typeof SettingsSearchPanel> | null>(null);
const searchOpen = ref(false);
const searchQuery = ref("");
/** 内容区滚动位置：搜索面板与内容区共用同一个滚动视口，来回切换要还回去。 */
let contentScroll = 0;
/** 结果面板的滚动位置：点结果去定位，返回结果时停回原处。 */
let searchReturnScroll = 0;
const canReturnToSearch = computed(() => !searchOpen.value && searchQuery.value.trim().length > 0);

function openSearch(): void {
  if (searchOpen.value) return;
  contentScroll = rootRef.value?.scrollTop ?? 0;
  searchOpen.value = true;
  void nextTick(() => {
    if (rootRef.value) rootRef.value.scrollTop = 0;
    searchPanelRef.value?.focusInput();
  });
}

/**
 * 关闭搜索面板。
 *
 * #67：Esc 关闭后焦点必须回到搜索入口 —— 否则焦点落在被隐藏的面板/输入框上，
 * 键盘用户会「丢焦点」（下一次 Tab 从文档开头重新数）。
 *
 * restoreScroll: false 用于「关闭搜索是为了去定位某个设置项」的情况：
 * 此时滚动落点由定位流程决定，恢复搜索前的滚动位置会把目标顶回视野外。
 */
function closeSearch(
  reason?: "escape" | "dismiss",
  options: { restoreScroll?: boolean } = {},
): void {
  if (!searchOpen.value) return;
  searchOpen.value = false;
  const restoreFocus = reason === "escape";
  const restoreScroll = options.restoreScroll !== false;
  void nextTick(() => {
    if (restoreScroll && rootRef.value) rootRef.value.scrollTop = contentScroll;
    if (restoreFocus) focusSearchEntry();
  });
}

/**
 * 搜索选择与外部定位请求共用：先离开搜索展示。
 *
 * 搜索面板与正文共用同一个滚动视口，搜索打开时正文容器被 v-show 收起 ——
 * 不收起搜索就切分类，切完也只是一个看不见的分区。
 * 结果面板的当前位置留给「返回搜索结果」；正文旧滚动位置不恢复（定位自己决定落点）。
 */
function exitSearchForReveal(): void {
  if (!searchOpen.value) return;
  searchReturnScroll = rootRef.value?.scrollTop ?? searchReturnScroll;
  closeSearch(undefined, { restoreScroll: false });
}

/** 搜索入口按钮：Esc 关闭搜索的唯一合理焦点落点（在设置导航里常驻）。 */
function focusSearchEntry(): void {
  rootRef.value?.querySelector<HTMLElement>('[data-testid="settings-search-entry"]')?.focus();
}

function toggleSearch(): void {
  if (searchOpen.value) closeSearch();
  else openSearch();
}

function returnToResults(): void {
  if (searchOpen.value) return;
  searchOpen.value = true;
  void nextTick(() => {
    if (rootRef.value) rootRef.value.scrollTop = searchReturnScroll;
    searchPanelRef.value?.focusInput();
  });
}

/* ---------------- 搜索定位：切分类 → 展开 → 滚动 + 短暂高亮 ---------------- */
const highlightedKey = ref<string | null>(null);
let highlightTimer: ReturnType<typeof setTimeout> | null = null;
const HIGHLIGHT_MS = 1600;

function clearHighlightTimer(): void {
  if (highlightTimer) {
    clearTimeout(highlightTimer);
    highlightTimer = null;
  }
}

function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
    else setTimeout(resolve, 16);
  });
}

/** 设置页是否已挂载：定位的等待循环在卸载后要立刻放弃（组件已不在，等下去没有意义）。 */
let revealMounted = false;

/**
 * 目标是否真的显示：自身或任一祖先被 v-show 收起（display:none）都不算。
 *
 * 「在 DOM 里」不等于「看得见」—— 正文容器与折叠组都用 v-show 保留 DOM，
 * 对隐藏目标滚动/高亮会让调用方以为定位成功，而用户仍然找不到入口（#5）。
 */
function isShownInLayout(node: HTMLElement | null): boolean {
  for (let el: HTMLElement | null = node; el; el = el.parentElement) {
    if (el.style?.display === "none") return false;
    const computed = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
    if (computed?.display === "none") return false;
    // 走到设置页根节点/文档体就不用再往上（再往上都是整页容器）
    if (el === rootRef.value || el === document.body) break;
  }
  return node !== null;
}

/**
 * 目标控件可能由集成方（模型面板）异步提供：等它真的挂上、且所在正文真的显示。
 * 找不到或始终看不见就不假装定位成功（不高亮、不滚到隐藏位置）。
 */
async function waitForRevealTarget(key: string): Promise<HTMLElement | null> {
  const deadline = Date.now() + 1500;
  for (;;) {
    const target = panelsRef.value?.querySelector<HTMLElement>(
      `[data-settings-key="${key}"]`,
    );
    if (target && isShownInLayout(target)) return target;
    // 页面已卸载就不要再等：调用方已经不在，接着等只会拖住测试/事件循环
    if (!revealMounted || Date.now() >= deadline) return null;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

async function focusRevealed(key: string): Promise<void> {
  const target = await waitForRevealTarget(key);
  if (!target) return;
  target.scrollIntoView?.({ block: "center" });
  clearHighlightTimer();
  target.classList.remove("is-revealed");
  // 同一个目标再点一次也要重新播放高亮：读一次布局强制回流
  void target.offsetWidth;
  target.classList.add("is-revealed");
  highlightedKey.value = key;
  highlightTimer = setTimeout(() => {
    target.classList.remove("is-revealed");
    if (highlightedKey.value === key) highlightedKey.value = null;
    highlightTimer = null;
  }, HIGHLIGHT_MS);
}

function revealCategory(target: RevealRequest): SettingsCategoryId | null {
  if (target.category) return target.category;
  return SETTINGS_SEARCH_INDEX.find((entry) => entry.key === target.key)?.category ?? null;
}

/**
 * 外部定位请求（全局问题 / 其他页面）与搜索共用同一条路径：
 * 退出搜索展示 → 切分类 → 触发折叠组展开（AdvGroup 监听同一个 token）
 * → 等正文可见 → 滚动 + 高亮实际入口。
 * 同一个 token 只应用一次（搜索选择会同时触发 watcher 与直接调用）。
 */
let revealAppliedToken = 0;
async function applyReveal(target: RevealRequest | null = settingsReveal.target): Promise<void> {
  if (!target || target.token === revealAppliedToken) return;
  revealAppliedToken = target.token;
  // 搜索打开时正文容器被 v-show 收起：先收起搜索，否则切完分类也只是看不见的分区（#5）。
  // 本次不恢复搜索前的滚动位置 —— 落点由下面的定位决定。
  exitSearchForReveal();
  const category = revealCategory(target);
  if (category) activeCategory.value = category;
  await nextTick();
  // 折叠组是 nextTick 里展开的；再等两帧让布局稳定后定位，避免滚动到旧位置
  await nextFrame();
  await nextFrame();
  await focusRevealed(target.key);
}

async function onSearchSelect(entry: SettingsSearchEntry): Promise<void> {
  exitSearchForReveal();
  requestSettingsReveal(entry.key, entry.fold ?? null, entry.category);
  await applyReveal();
}

function selectCategory(id: SettingsCategoryId): void {
  if (id === activeCategory.value) {
    if (searchOpen.value) closeSearch();
    return;
  }
  activeCategory.value = id;
  if (searchOpen.value) closeSearch();
}

/**
 * 返回（#48）：从互动页进入就回原板面（含当时的查询参数/片段），
 * 直达设置（深链 / 启动即设置）默认回对话页。
 *
 * 返回目标是「进入设置那一刻」记录的真实来源（router 守卫写在 router.ts），
 * 设置页内部的分类切换、搜索都不改变它。
 */
function backToSource(): void {
  const path = settingsReturnPath();
  void router.push(path === "/" ? { name: "conversation" } : { path }).catch(() => {
    /* 单测环境没有真实路由：返回内容页失败不影响设置页自身 */
  });
}

/** 返回按钮文案随来源变化：从互动进来时写「返回互动」，不误称「返回对话」。 */
const backLabel = settingsReturnPath().startsWith("/interactive") ? "返回互动" : "返回对话";
const backDescription = backLabel === "返回互动"
  ? "回到互动页的原板面（未保存的修改会丢弃）"
  : "回到对话页（未保存的修改会丢弃）";

/* ---------------- 生命周期 ---------------- */
/**
 * 外部定位请求可能在两种时机到达：
 * - 设置页尚未打开（动作先登记 target，再 router.push）→ 挂载后消费；
 * - 设置页已经打开（同一入口再点一次）→ token 变化即重新定位。
 */
watch(
  () => settingsReveal.target?.token,
  () => {
    if (revealMounted) void applyReveal();
  },
);

onMounted(() => {
  revealMounted = true;
  ui.settingsSection = activeCategory.value;
  // 只读事实表按「本次进入」重新建立，避免把上次会话的真值当当前值
  resetEffectiveFacts();
  resetModelFacts();
  syncViewport();
  window.addEventListener("resize", syncViewport);
  // 首次进入：消费动作在跳转前登记的定位请求（例如缺凭据 → 添加 Key）
  void applyReveal();
});

onUnmounted(() => {
  revealMounted = false;
  window.removeEventListener("resize", syncViewport);
  clearHighlightTimer();
  ui.settingsSection = activeCategory.value;
  clearSettingsReveal();
  // 注意：这里**不**保存任何草稿、也不发写请求 —— 离开即丢弃未保存修改（§5）
});
</script>

<template>
  <div
    ref="rootRef"
    class="qio-settings"
    v-qio-scrollbar
    data-qio-fit
    data-testid="settings-page"
    :data-settings-page="activeCategory"
    :data-nav-layout="narrow ? 'top' : 'side'"
  >
    <SettingsNav
      :categories="SETTINGS_CATEGORIES"
      :active="activeCategory"
      :narrow="narrow"
      :search-open="searchOpen"
      :can-return-to-search="canReturnToSearch"
      :back-label="backLabel"
      :back-description="backDescription"
      @select="selectCategory"
      @back="backToSource"
      @toggle-search="toggleSearch"
      @return-to-results="returnToResults"
    />

    <div class="set-main">
      <SettingsSearchPanel
        ref="searchPanelRef"
        :query="searchQuery"
        :open="searchOpen"
        @update:query="searchQuery = $event"
        @select="onSearchSelect"
        @close="closeSearch($event)"
      />

      <div v-show="!searchOpen" ref="panelsRef" class="set-panels" data-testid="settings-panels">
        <RegularSection
          v-show="activeCategory === 'regular'"
          id="set-panel-regular"
          role="tabpanel"
          aria-labelledby="set-tab-regular"
        />
        <ModelServicesSection
          v-show="activeCategory === 'models'"
          id="set-panel-models"
          role="tabpanel"
          aria-labelledby="set-tab-models"
        />
        <MemorySection
          v-show="activeCategory === 'memory'"
          id="set-panel-memory"
          role="tabpanel"
          aria-labelledby="set-tab-memory"
        />
        <ToolsSection
          v-show="activeCategory === 'tools'"
          id="set-panel-tools"
          role="tabpanel"
          aria-labelledby="set-tab-tools"
        />
        <AboutSection
          v-show="activeCategory === 'about'"
          id="set-panel-about"
          role="tabpanel"
          aria-labelledby="set-tab-about"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 单一主滚动视口：整页只有这里纵向滚动（导航 sticky、内容不再各自滚动）。
   横向锁死：内容本身必须能换行，clip 只作边界保护（§15.3）。 */
.qio-settings {
  height: 100%;
  overflow-y: auto;
  overflow-x: clip;
  padding: 18px 22px 60px;
  background: var(--bg-base);
  color: var(--text-primary);
  font-family: var(--sans);
  /* 从对话页进入设置：只做一次短淡入，不做整页位移（§13.2） */
  animation: settings-in var(--dur-page-in) var(--ease-out) both;
}
@keyframes settings-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
</style>
