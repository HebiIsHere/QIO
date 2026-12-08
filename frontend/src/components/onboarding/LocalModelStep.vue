<script setup lang="ts">
/**
 * 首次引导里的「本地模型」一步：下载 / 进度 / 失败重试 / 热接。
 *
 * 三条约定（与产品决策一致）：
 * - **不阻塞**：下载失败可以「稍后再说」进主页，应用靠 BM25 仍可用；
 * - 进度是常驻事实（来自壳的 status + 进度事件），不是一次性的 toast；
 * - 下完不等于可用：这里会顺手调后端热接，成功才显示「已启用」。
 */
import { computed, onMounted } from "vue";
import { useModelPackStore } from "../../stores/modelPack";

const store = useModelPackStore();

const percent = computed(() => store.percent);
const stateText = computed(() => {
  const status = store.status;
  if (store.active) return "语义检索已启用（本地模型已在运行）";
  if (!status) return "正在读取模型状态…";
  switch (status.state) {
    case "ok":
      return store.reloading ? "模型包已就位，正在启用…" : "模型包已就位，尚未启用";
    case "downloading":
      return "正在下载模型包…";
    case "paused":
      return "上次下载中断，可以继续（断点保留）";
    case "failed":
      return "上次下载失败，可以重试";
    case "no-manifest":
      return "本次构建没有附带模型包清单，语义检索不可用";
    case "invalid-manifest":
      return "模型包清单不合法，语义检索不可用";
    default:
      return "尚未下载（约 55MB），下载后语义检索才生效";
  }
});

/** 需要用户点一下才能继续的情况：没下完 / 下完没启用。 */
const action = computed<"install" | "activate" | null>(() => {
  if (store.busy || store.reloading) return null;
  if (store.ready && !store.active) return "activate";
  if (store.status && ["not-ready", "paused", "failed"].includes(store.status.state)) {
    return "install";
  }
  return null;
});

const actionLabel = computed(() =>
  action.value === "activate"
    ? (store.error ? "重试启用" : "立即启用")
    : action.value === "install"
      ? (store.error ? "重试下载" : "下载模型包")
      : "",
);

async function run(): Promise<void> {
  if (action.value === "activate") {
    await store.activate();
  } else if (action.value === "install") {
    await store.install();
  }
}

onMounted(() => {
  void store.subscribe();
  void store.refresh();
});
</script>

<template>
  <div class="local-model" data-testid="local-model-step">
    <p class="local-model__state" data-testid="local-model-state">{{ stateText }}</p>

    <p v-if="store.status && !store.ready" class="local-model__hint">
      本地语义检索模型约 55MB，从 QIO 自己的下载源获取，只在本机运行；下载失败不影响聊天，
      只用关键词检索，之后可以随时再下。
    </p>

    <div v-if="store.busy || store.progress" class="local-model__progress" data-testid="local-model-progress">
      <div class="local-model__bar" :style="{ width: (percent ?? 0) + '%' }"></div>
      <span class="local-model__percent mono">{{ percent === null ? "准备中…" : percent + "%" }}</span>
    </div>

    <p v-if="store.error" class="local-model__error" role="alert" data-testid="local-model-error">
      {{ store.error }}
    </p>

    <button
      v-if="action"
      type="button"
      class="local-model__button"
      data-testid="local-model-action"
      :disabled="store.busy || store.reloading"
      @click="run"
    >
      {{ actionLabel }}
    </button>

    <p v-if="!store.active && !store.busy" class="local-model__later">
      可以先跳过：设置页「模型与服务」里随时能继续。
    </p>
  </div>
</template>

<style scoped>
.local-model {
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: flex-start;
}
.local-model__state {
  margin: 0;
  color: var(--text-primary);
  font-size: 14px;
}
.local-model__hint,
.local-model__later {
  margin: 0;
  color: var(--text-muted);
  font-size: 12px;
}
.local-model__error {
  margin: 0;
  color: var(--danger);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.local-model__progress {
  position: relative;
  width: 100%;
  max-width: 420px;
  height: 6px;
  border-radius: 999px;
  background: var(--border-subtle);
  overflow: hidden;
}
.local-model__bar {
  height: 100%;
  background: var(--accent);
  transition: width 120ms linear;
}
.local-model__percent {
  display: block;
  margin-top: 4px;
  color: var(--text-muted);
  font-size: 12px;
}
.local-model__button {
  padding: 6px 14px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: transparent;
  color: var(--text-primary);
  font-size: 13px;
  cursor: pointer;
}
.local-model__button:disabled {
  cursor: default;
  color: var(--text-muted);
}
</style>
