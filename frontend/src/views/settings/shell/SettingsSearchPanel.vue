<script setup lang="ts">
/**
 * 设置搜索（12）：输入框迁到顶部全局栏中部，结果仍留在设置页内容区。
 *
 * - 索引是静态的（searchIndex.ts），搜索本身同步、离线、不会失败；
 * - 输入框 Teleport 到 WindowChrome 的 #qio-settings-chrome-search（设置路由才存在）；
 *   目标不存在（组件单测 / 非设置路由）时就地渲染，行为不变；
 * - 关键词与结果位置由父组件持有：面板用 v-show 常驻，关闭再打开时输入框内容、
 *   结果列表与页面滚动位置都不丢（「返回搜索结果」走的就是这条路径）；
 * - 只有输入框 / 按钮 / 结果行接收点击：全局栏其余空白仍归拖动面。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import QIcon from "../../../components/ui/QIcon.vue";
import QIconButton from "../../../components/ui/QIconButton.vue";
import { settingsCategoryLabel } from "../types";
import {
  groupSearchResults,
  searchSettings,
  type SettingsSearchEntry,
} from "../searchIndex";

const props = withDefaults(
  defineProps<{ query: string; open: boolean; indexError?: boolean }>(),
  { indexError: false },
);

const emit = defineEmits<{
  "update:query": [value: string];
  select: [entry: SettingsSearchEntry];
  /** reason：escape 表示键盘关闭（焦点要还给输入框），dismiss 表示点关闭按钮 */
  close: [reason: "escape" | "dismiss"];
  /** 用户把焦点 / 输入放进搜索：父组件据此打开结果区。 */
  open: [];
}>();

const inputRef = ref<HTMLInputElement | null>(null);
const resultsRef = ref<HTMLElement | null>(null);
/** 全局栏挂载点：设置路由才存在；找不到时就地渲染（单测 / 旧壳）。 */
const barTarget = ref<HTMLElement | null>(null);
let targetObserver: MutationObserver | null = null;
/**
 * 关闭搜索 / 返回搜索时会把焦点交还输入框；这次聚焦只恢复焦点，
 * 不能再次触发「打开结果」，否则 Esc 等于没反应。
 */
let suppressActivate = false;

const trimmed = computed(() => props.query.trim());
const results = computed<SettingsSearchEntry[]>(() => searchSettings(props.query));
const groups = computed(() => groupSearchResults(results.value));

function resolveBarTarget(): void {
  if (typeof document === "undefined" || barTarget.value) return;
  const target = document.getElementById("qio-settings-chrome-search");
  if (!target) return;
  barTarget.value = target;
  targetObserver?.disconnect();
  targetObserver = null;
}

onMounted(() => {
  if (typeof document === "undefined") return;
  resolveBarTarget();
  void nextTick(resolveBarTarget);
  // 路由切换时 WindowChrome 与设置页同一帧挂载，挂载点可能晚一拍出现：
  // 有界地观察 DOM，找到后立刻断开（不留下常驻监听）。
  if (!barTarget.value && typeof MutationObserver !== "undefined") {
    targetObserver = new MutationObserver(resolveBarTarget);
    targetObserver.observe(document.body, { childList: true, subtree: true });
  }
});

onBeforeUnmount(() => {
  targetObserver?.disconnect();
  targetObserver = null;
});

function onInput(event: Event): void {
  emit("update:query", (event.target as HTMLInputElement).value);
  emit("open");
}

function onFocus(): void {
  if (suppressActivate) {
    suppressActivate = false;
    return;
  }
  emit("open");
}

function clearQuery(): void {
  emit("update:query", "");
  void nextTick(() => inputRef.value?.focus());
}

/** 用户点击搜索框 / 入口：打开结果区并进入输入（一次点击即可）。 */
function activate(): void {
  emit("open");
  inputRef.value?.focus();
}

/** 父组件把焦点交还搜索入口时调用（不重新展开结果）。 */
function focusInput(): void {
  suppressActivate = true;
  void nextTick(() => {
    inputRef.value?.focus();
    // focus 事件在 nextTick 里同步派发；下一微任务再解除抑制，避免焦点事件被吞。
    queueMicrotask(() => {
      suppressActivate = false;
    });
  });
}

/** 中文输入法组字中的按键（含 Esc 取消选字）属于输入法，不能当成面板操作。 */
function isComposingKey(event: KeyboardEvent): boolean {
  return event.isComposing || event.keyCode === 229;
}

function onInputKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") {
    if (isComposingKey(event)) return;
    event.preventDefault();
    emit("close", "escape");
    return;
  }
  if (event.key === "ArrowDown" && results.value.length) {
    event.preventDefault();
    hitElements()[0]?.focus();
  }
}

function hitElements(): HTMLButtonElement[] {
  const root = resultsRef.value;
  if (!root) return [];
  return Array.from(root.querySelectorAll<HTMLButtonElement>("[data-search-hit]"));
}

/** 结果列表里的方向键：在命中项之间移动焦点（不改变页面滚动容器）。 */
function onResultsKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") {
    if (isComposingKey(event)) return;
    event.preventDefault();
    emit("close", "escape");
    return;
  }
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const hits = hitElements();
  if (!hits.length) return;
  const current = hits.findIndex((hit) => hit === document.activeElement);
  let next = current;
  if (event.key === "Home") next = 0;
  else if (event.key === "End") next = hits.length - 1;
  else if (event.key === "ArrowDown") next = current < 0 ? 0 : Math.min(hits.length - 1, current + 1);
  else next = current <= 0 ? 0 : current - 1;
  event.preventDefault();
  hits[next]?.focus();
}

defineExpose({ focusInput });
</script>

<template>
  <section class="set-search" aria-label="设置搜索">
    <Teleport :to="barTarget || 'body'" :disabled="!barTarget">
      <div class="set-search__bar" data-testid="settings-search-bar">
        <div class="set-search__field" data-testid="settings-search-entry" @click="activate">
          <QIcon class="set-search__icon" name="search" :size="14" />
          <input
            ref="inputRef"
            class="set-search__input"
            type="search"
            :value="query"
            aria-label="搜索设置"
            placeholder="搜索设置"
            autocomplete="off"
            spellcheck="false"
            data-testid="settings-search-input"
            @focus="onFocus"
            @input="onInput"
            @keydown="onInputKeydown"
          />
          <QIconButton
            v-if="trimmed"
            class="set-search__clear"
            icon="close"
            label="清空搜索"
            description="清空关键词并回到未搜索状态"
            size="sm"
            @click="clearQuery"
          />
          <QIconButton
            v-if="open"
            class="set-search__close"
            icon="close"
            label="关闭搜索"
            description="关闭搜索结果，回到设置内容"
            size="sm"
            @click="emit('close', 'dismiss')"
          />
        </div>
      </div>
    </Teleport>

    <div v-show="open" class="set-search__panel" data-testid="settings-search-panel">
      <p v-if="!trimmed" class="set-search__hint">
        输入设置名称、用途或参数名；例如「主题」「权限模式」「记忆整理」「返回条数」。
      </p>

      <p v-else-if="indexError" class="set-search__state err" role="alert" data-testid="settings-search-error">
        搜索索引暂时不可用。可以继续按分类浏览设置，或稍后再试。
      </p>

      <div v-else-if="!results.length" class="set-search__state" data-testid="settings-search-empty">
        <div class="set-search__state-title">没有找到「{{ trimmed }}」</div>
        <div class="set-search__state-desc">
          试试设置名称或用途名：主题、权限模式、默认模型、记忆整理、返回条数。
        </div>
      </div>

      <div v-else ref="resultsRef" class="set-search__results" @keydown="onResultsKeydown">
        <p class="set-search__count" role="status">{{ results.length }} 项结果</p>
        <template v-for="group in groups" :key="group.category">
          <h3 class="set-search__group">{{ settingsCategoryLabel(group.category) }}</h3>
          <ul class="set-search__list">
            <li v-for="entry in group.entries" :key="entry.key" class="set-search__item">
              <button
                type="button"
                class="set-search__hit"
                :data-search-hit="entry.key"
                @click="emit('select', entry)"
              >
                <span class="set-search__hit-title">{{ entry.title }}</span>
                <span class="set-search__hit-desc">{{ entry.description }}</span>
              </button>
            </li>
          </ul>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* 顶部栏里的搜索框：外观沿用互动模式（胶囊、bg-inset、内嵌放大镜）。 */
.set-search__bar {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  width: 100%;
}
.set-search__field {
  position: relative;
  display: flex;
  align-items: center;
  width: 100%;
  min-width: 0;
  height: 28px;
  padding: 0 6px 0 24px;
  border: 1px solid transparent;
  border-radius: var(--r-pill);
  background: var(--bg-inset);
  color: var(--text-secondary);
  pointer-events: auto;
  user-select: text;
  -webkit-user-select: text;
  transition:
    border-color var(--dur-fast) var(--ease),
    background var(--dur-fast) var(--ease);
}
.set-search__field:hover {
  border-color: var(--border-subtle);
}
.set-search__field:focus-within {
  border-color: var(--border-strong);
  background: var(--bg-surface);
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.set-search__icon {
  position: absolute;
  left: 8px;
  color: var(--text-muted);
  pointer-events: none;
}
.set-search__input {
  width: 100%;
  height: 100%;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-primary);
  font: inherit;
  font-size: var(--fs-sm);
  outline: none;
}
.set-search__input::placeholder {
  color: var(--text-muted);
}
.set-search__input:focus-visible {
  outline: none;
}
.set-search__clear,
.set-search__close {
  flex: none;
}
.set-search__panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
</style>
