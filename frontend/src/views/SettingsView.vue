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
import type { SettingsSearchEntry } from "./settings/searchIndex";
import {
  requestSettingsReveal,
  clearSettingsReveal,
  settingsReveal,
} from "./settings/reveal";
import { findSettingsSearchEntry } from "./settings/searchIndex";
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
const activeCategory = ref<SettingsCategoryId>(
  isCategoryId(ui.settingsSection) ? ui.settingsSection : "regular",
);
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
 */
function closeSearch(reason?: "escape" | "dismiss", restoreScroll = true): void {
  if (!searchOpen.value) return;
  searchOpen.value = false;
  const restoreFocus = reason === "escape";
  void nextTick(() => {
    // 外部定位（#5）不能把本次落点顶回搜索前的位置：交给 reveal 自己滚动。
    if (restoreScroll && rootRef.value) rootRef.value.scrollTop = contentScroll;
    if (restoreFocus) focusSearchEntry();
  });
}

/**
 * 离开搜索去定位：与「返回搜索结果」共用同一套现场。
 *
 * 外部定位先把搜索收起，但不恢复旧滚动位置 —— 否则 closeSearch 的延迟回填会和
 * reveal 的滚动互相覆盖，用户看到的是「跳过去又被弹回去」。
 */
function exitSearchForReveal(): void {
  if (!searchOpen.value) return;
  closeSearch(undefined, false);
}

/** 搜索入口（12）：输入框在顶部全局栏中部；Esc 关闭后焦点回到这里。 */
function focusSearchEntry(): void {
  searchPanelRef.value?.focusInput();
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

/**
 * 定位真正的控件。
 *
 * 「模型与服务」面板是**异步**挂载的：包装容器一出现就有 data-settings-key，
 * 但里面的真实控件要等目录接口返回。在 loading 期间滚动到空容器等于假装定位成功，
 * 所以 models.panel 必须等面板初始化结束（成功或失败都算结束）才返回目标。
 */
function findRevealTarget(key: string): HTMLElement | null {
  const root = panelsRef.value;
  if (!root) return null;
  const target = root.querySelector<HTMLElement>(`[data-settings-key="${key}"]`);
  if (!target) return null;
  // 目标或它的祖先被 display:none 隐藏（折叠组未展开 / 搜索面板还盖着）时，
  // DOM 里有这个 key 也不等于用户看得见 —— 这时不能滚动、不能高亮，继续等。
  if (!isShownInLayout(target)) return null;
  if (key === "models.panel" && !modelsPanelSettled(target)) return null;
  return target;
}

/** 目标在布局里是否真的显示（逐级检查 display；jsdom 下看内联/computed）。 */
function isShownInLayout(target: HTMLElement): boolean {
  if (typeof document === "undefined") return true;
  let node: HTMLElement | null = target;
  while (node) {
    if (node === rootRef.value || node === document.body) break;
    if (typeof getComputedStyle === "function") {
      if (getComputedStyle(node).display === "none") return false;
    } else if (node.style && node.style.display === "none") {
      return false;
    }
    node = node.parentElement;
  }
  return true;
}

/** 模型面板是否已经走完初始化（loading 不算「可见」，失败态也算初始化结束）。 */
function modelsPanelSettled(target: HTMLElement): boolean {
  const panel = target.querySelector<HTMLElement>('[data-testid="models-panel"]');
  if (!panel) {
    // 面板渲染异常时容器里是自绘错误提示：那也是真实状态，可以定位。
    return target.querySelector('[data-testid="settings-models-error"]') !== null;
  }
  return panel.querySelector('.loading[role="status"]') === null;
}

/** 目标里第一个可聚焦控件（没有就聚焦目标自身，不伪造焦点）。 */
const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusControl(target: HTMLElement, key: string): void {
  if (typeof (target as { focus?: unknown }).focus !== "function") return;
  if (key === "models.panel") {
    // 面板本身是结论区；先聚焦容器（tabindex=-1），不替用户按到某个动作按钮上。
    if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
    return;
  }
  const control = target.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
  if (control) {
    control.focus({ preventScroll: true });
    return;
  }
  if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
  target.focus({ preventScroll: true });
}

/**
 * 等真实控件出现再滚动 / 高亮 / 聚焦。
 *
 * 不能只等两帧：模型面板可能在网络返回前一直只有 loading。
 * 最多等 REVEAL_TIMEOUT_MS；超时就不假装定位成功（不滚动、不高亮）。
 */
// 模型目录读取上限是 15s（services/api.ts read timeout）：定位等待不能短于它，
// 否则冷启动/慢盘时用户看到点搜索结果「没反应」。超时仍不假装成功，只是多等真实数据。
const REVEAL_TIMEOUT_MS = 16000;
let revealRunId = 0;

async function revealWhenReady(key: string): Promise<boolean> {
  const run = ++revealRunId;
  const deadline = Date.now() + REVEAL_TIMEOUT_MS;
  for (;;) {
    if (run !== revealRunId) return false;
    const target = findRevealTarget(key);
    if (target) {
      revealTarget(key, target);
      return true;
    }
    if (Date.now() >= deadline) return false;
    await nextFrame();
    await nextTick();
  }
}

function revealTarget(key: string, target: HTMLElement): void {
  target.scrollIntoView?.({ block: "center" });
  clearHighlightTimer();
  target.classList.remove("is-revealed");
  // 同一个目标再点一次也要重新播放高亮：读一次布局强制回流
  void target.offsetWidth;
  target.classList.add("is-revealed");
  highlightedKey.value = key;
  focusControl(target, key);
  highlightTimer = setTimeout(() => {
    target.classList.remove("is-revealed");
    if (highlightedKey.value === key) highlightedKey.value = null;
    highlightTimer = null;
  }, HIGHLIGHT_MS);
}

async function onSearchSelect(entry: SettingsSearchEntry): Promise<void> {
  searchReturnScroll = rootRef.value?.scrollTop ?? 0;
  searchOpen.value = false;
  activeCategory.value = entry.category;
  requestSettingsReveal(entry.key, entry.fold ?? null);
  // 折叠组（含模型面板的用途分配）在 settingsReveal 变化后展开；等真实控件出现再定位。
  await nextTick();
  await revealWhenReady(entry.key);
}

/**
 * 深链定位（C2 的全局问题动作等外部调用）：
 * - 外部只改 ui.settingsSection：切分类；
 * - 外部再调 requestSettingsReveal(key)：切到 key 所属分类、等真实控件出现、滚动并聚焦。
 * 两者都不动搜索的返回现场（关键词/结果滚动位置），返回结果仍回到原来那一屏。
 */
async function revealFromExternal(key: string, category: SettingsCategoryId): Promise<void> {
  exitSearchForReveal();
  if (activeCategory.value !== category) activeCategory.value = category;
  await nextTick();
  await revealWhenReady(key);
}

function onRevealRequest(): void {
  const request = settingsReveal.target;
  if (!request) return;
  const entry = findSettingsSearchEntry(request.key);
  const category = entry?.category ?? activeCategory.value;
  void revealFromExternal(request.key, category);
}

watch(
  () => settingsReveal.target?.token,
  () => onRevealRequest(),
);

/** 外部（其他页面/全局问题动作）改 ui.settingsSection：设置页已挂载时也要真的切过去。 */
watch(
  () => ui.settingsSection,
  (section) => {
    if (!isCategoryId(section)) return;
    if (section === activeCategory.value) return;
    activeCategory.value = section;
  },
);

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
onMounted(() => {
  ui.settingsSection = activeCategory.value;
  // 只读事实表按「本次进入」重新建立，避免把上次会话的真值当当前值
  resetEffectiveFacts();
  resetModelFacts();
  syncViewport();
  window.addEventListener("resize", syncViewport);
  // 从其他页面带过来的深链请求（先 requestSettingsReveal、再导航到设置）：
  // 等本次挂载的分区把真实控件渲染出来后再定位，不等就等于丢了这次请求。
  if (settingsReveal.target) void nextTick().then(onRevealRequest);
});

onUnmounted(() => {
  window.removeEventListener("resize", syncViewport);
  clearHighlightTimer();
  // 作废还在等待异步控件的定位循环：卸载后不许再滚动/聚焦旧节点
  revealRunId += 1;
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
      :can-return-to-search="canReturnToSearch"
      :back-label="backLabel"
      :back-description="backDescription"
      @select="selectCategory"
      @back="backToSource"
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
        @open="openSearch"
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
