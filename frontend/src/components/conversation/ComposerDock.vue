<script setup lang="ts">
/**
 * 输入区外壳（v5）：模式切换 / 输入胶囊 / 记忆星球入口 + **浮在消息上**的辅助入口行。
 *
 * 结构：
 *   [模式切换]  [输入胶囊]  [记忆星球固定槽]
 *                 ↑ 上方浮层：ComposerEntries（按钮行 / 展开面板）
 *
 * 对齐与布局规则（本轮修复 03/11）：
 * - 入口行不再占输入区网格的高度：它绝对定位，锚点取**输入胶囊的真实上缘**，
 *   所以消息区可以一直画到输入框顶边；
 * - 浮层容器本身 pointer-events:none，只有真实按钮 / 打开的面板接收点击，
 *   空白处继续交给消息区滚动与选择文字；
 * - 入口行出现 / 消失 / 换行 / 展开面板时只改变浮层自身高度，输入胶囊与消息区高度不动；
 * - 消息流通过 composerMetrics 的 entriesHeight 补底部滚动余量（见 MessageStream）。
 */
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import Composer from "../Composer.vue";
import ComposerEntries from "./ComposerEntries.vue";
import ConversationModeSwitch from "./ConversationModeSwitch.vue";

const dockRef = ref<HTMLElement | null>(null);
/**
 * 浮层底边距 dock 底边的像素值：让浮层底边停在输入胶囊顶边上方 8px。
 * 输入框多行变高 / 窗口缩放时重新量；不依赖固定胶囊高度。
 */
const entriesBottom = ref(0);
const ENTRY_GAP_PX = 8;
let resizeObserver: ResizeObserver | null = null;
let raf = 0;

function measureEntriesAnchor(): void {
  raf = 0;
  const dock = dockRef.value;
  if (!dock) return;
  const pill = dock.querySelector<HTMLElement>(".input-pill");
  if (!pill) return;
  const dockRect = dock.getBoundingClientRect();
  const pillRect = pill.getBoundingClientRect();
  // 浮层 bottom 是相对 dock 的：dock 底边 - 胶囊顶边 + 间距。
  entriesBottom.value = Math.max(0, dockRect.bottom - pillRect.top + ENTRY_GAP_PX);
}

function scheduleMeasure(): void {
  if (raf) return;
  raf = requestAnimationFrame(measureEntriesAnchor);
}

onMounted(() => {
  scheduleMeasure();
  void nextTick(scheduleMeasure);
  if (typeof ResizeObserver !== "undefined" && dockRef.value) {
    resizeObserver = new ResizeObserver(scheduleMeasure);
    resizeObserver.observe(dockRef.value);
    const pill = dockRef.value.querySelector<HTMLElement>(".input-pill");
    if (pill) resizeObserver.observe(pill);
  }
  window.addEventListener("resize", scheduleMeasure);
});

onBeforeUnmount(() => {
  if (raf) cancelAnimationFrame(raf);
  raf = 0;
  resizeObserver?.disconnect();
  resizeObserver = null;
  window.removeEventListener("resize", scheduleMeasure);
});
</script>

<template>
  <div ref="dockRef" class="composer-dock">
    <div class="composer-grid">
      <div class="composer-mode-cell">
        <ConversationModeSwitch />
      </div>
      <div class="composer-stack">
        <!--
          辅助入口浮层：不参与 grid 排版，锚到输入胶囊上缘。
          空白区域 pointer-events:none（见 ComposerEntries），只有按钮和面板可点。
        -->
        <div
          class="composer-entries-layer"
          :style="entriesBottom ? { bottom: entriesBottom + 'px' } : undefined"
        >
          <ComposerEntries />
        </div>
        <Composer />
      </div>
      <div v-if="$slots.planet" class="composer-planet-cell">
        <slot name="planet" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.composer-dock {
  flex: none;
  min-width: 0;
  position: relative;
  z-index: 2;
  /* 左右留白与消息流同一套（.chat-box 上的 --chat-pad-inline）；
     底部留白 = 胶囊到消息框下缘的距离。 */
  padding: 0 var(--chat-pad-inline, 12px) var(--chat-pad-bottom, 12px);
  /* 星球入口直径 = 输入胶囊单行高度（球直径 = 输入框高度） */
  --planet-size: var(--composer-pill-h, 54px);
}
/*
 * 一个 grid 排「模式 | 胶囊（≤860px） | 星球」。
 * 入口行不在 grid 里：它是 .composer-stack 内绝对定位的浮层，
 * 所以出现 / 换行 / 展开面板都不会推动输入胶囊或改变 dock 高度。
 */
.composer-grid {
  display: grid;
  grid-template-columns: auto minmax(0, 860px) var(--planet-size, 54px);
  grid-template-rows: auto;
  column-gap: 12px;
  align-items: center;
  justify-content: center;
  width: 100%;
  max-width: 1070px;
  margin: 0 auto;
  min-width: 0;
}
.composer-stack {
  grid-column: 2;
  grid-row: 1;
  position: relative;
  width: 100%;
  max-width: 860px;
  min-width: 0;
}
/* 浮层：底边由脚本量到输入胶囊顶边上方 8px；绝对定位，不占 dock 高度。 */
/* 只给**外层定位层**用独立类名：如果也叫 .composer-entries，Vue 会把父作用域
   样式同时命中子组件根节点，子组件就会再绝对定位一次（实测按钮被顶高 96px）。 */
.composer-entries-layer {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(var(--composer-pill-h, 54px) + 8px);
  z-index: 13;
  display: flex;
  flex-direction: column;
  min-width: 0;
  pointer-events: none;
}
.composer-entries-layer :deep(.entry-row) {
  /* 与胶囊的间距由浮层定位统一给；这里不再额外占一条底边距。 */
  padding-bottom: 0;
}
.composer-entries-layer :deep(.panel) {
  /* 打开的面板是真实交互区：整块接收点击（空白按钮行仍然穿透）。 */
  pointer-events: auto;
}
.composer-mode-cell {
  grid-column: 1;
  grid-row: 1;
  align-self: center;
  min-width: 0;
}
.composer-planet-cell {
  grid-column: 3;
  grid-row: 1;
  width: var(--planet-size, 54px);
  display: flex;
  align-items: center;
  justify-content: center;
}
.composer-planet-cell :deep(.dock.anchored) {
  width: var(--planet-size, 54px);
  height: var(--planet-size, 54px);
}
.composer-planet-cell :deep(.orb) {
  width: 100% !important;
  height: 100% !important;
}
@media (max-width: 1100px) {
  .composer-grid {
    column-gap: 12px;
  }
}
@media (max-width: 700px) {
  .composer-mode-cell :deep(.mode-text) {
    display: none;
  }
  .composer-grid {
    column-gap: 8px;
  }
}
</style>
