<script setup lang="ts">
/**
 * 语义检索模型包（M2-3）：设置页「模型与服务」里的一个小块。
 *
 * 只做三件事：显示当前状态、触发安装、显示进度。
 * 失败一律把壳的原始错误显示出来（不猜原因），并且不影响其它设置。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  installModelPack,
  listenModelPackProgress,
  readModelPackStatus,
  type ModelPackProgress,
  type ModelPackStatus,
} from "../../services/modelPack";

const status = ref<ModelPackStatus | null>(null);
const busy = ref(false);
const error = ref<string | null>(null);
const progress = ref<ModelPackProgress | null>(null);
const installed = ref(false);
let stopProgress: (() => void) | null = null;

const percent = computed(() => {
  const value = progress.value;
  if (!value || !value.total) return null;
  return Math.max(0, Math.min(100, Math.round((value.downloaded / value.total) * 100)));
});

const progressText = computed(() => {
  const value = progress.value;
  if (!value) return "";
  const got = (value.downloaded / 1024 / 1024).toFixed(1);
  const total = (value.total / 1024 / 1024).toFixed(1);
  const pct = percent.value === null ? "" : " · " + percent.value + "%";
  return got + " / " + total + " MB" + pct;
});

const stateText = computed(() => {
  if (!status.value) return "正在读取模型状态…";
  switch (status.value.state) {
    case "ok":
      return "已就位：" + status.value.name + "（" + status.value.variant + "）";
    case "not-ready":
      return "未就位：首次使用语义检索前需要下载一次模型包";
    case "no-manifest":
      return "本次构建没有附带模型包清单，语义检索不可用";
    case "invalid-manifest":
      return "模型包清单不合法，语义检索不可用";
    default:
      return status.value.detail;
  }
});

const canInstall = computed(() => !busy.value && status.value?.state === "not-ready");

async function refresh(): Promise<void> {
  try {
    const value = await readModelPackStatus();
    // 浏览器预览（没有桌面壳）返回 null：如实说明，别停在一句「正在读取」上。
    status.value =
      value ??
      {
        ready: false,
        state: "preview",
        name: "",
        variant: "",
        version: "",
        detail: "浏览器预览里没有桌面壳：模型包由安装版管理。",
      };
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  }
}

async function start(): Promise<void> {
  if (!canInstall.value) return;
  busy.value = true;
  error.value = null;
  installed.value = false;
  try {
    const outcome = await installModelPack();
    installed.value = outcome.installed || outcome.reason === "migrated";
    await refresh();
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    busy.value = false;
    progress.value = null;
  }
}

onMounted(async () => {
  stopProgress = await listenModelPackProgress((value) => {
    progress.value = value;
  });
  await refresh();
});

onUnmounted(() => {
  stopProgress?.();
  stopProgress = null;
});
</script>

<template>
  <div class="pack" data-testid="model-pack-card">
    <p class="pack__state" data-testid="model-pack-state">{{ stateText }}</p>
    <p v-if="status && status.state === 'not-ready'" class="pack__hint">
      模型包约 55MB，从 QIO 自己的下载源获取；校验通过后才会启用。
    </p>
    <p v-if="installed" class="pack__ok" data-testid="model-pack-installed">
      已下载完成，重启 QIO 后语义检索生效。
    </p>
    <p v-if="error" class="pack__error" role="alert" data-testid="model-pack-error">
      安装失败：{{ error }}
    </p>
    <div v-if="busy" class="pack__progress" data-testid="model-pack-progress">
      <div class="pack__bar" :style="{ width: (percent ?? 0) + '%' }"></div>
      <span class="pack__progress-text mono">{{ progressText || "准备中…" }}</span>
    </div>
    <button
      v-if="status && status.state === 'not-ready'"
      type="button"
      class="pack__button"
      :disabled="!canInstall"
      data-testid="model-pack-install"
      @click="start"
    >
      {{ busy ? "正在下载…" : "下载模型包" }}
    </button>
  </div>
</template>

<style scoped>
.pack {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}
.pack__state {
  margin: 0;
  color: var(--text-primary);
  font-size: 13px;
}
.pack__hint {
  margin: 0;
  color: var(--text-muted);
  font-size: 12px;
}
.pack__ok {
  margin: 0;
  color: var(--text-primary);
  font-size: 12px;
}
.pack__error {
  margin: 0;
  color: var(--danger);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.pack__progress {
  position: relative;
  width: 100%;
  max-width: 420px;
  height: 6px;
  border-radius: 999px;
  background: var(--border-subtle);
  overflow: hidden;
}
.pack__bar {
  height: 100%;
  background: var(--accent);
  transition: width 120ms linear;
}
.pack__progress-text {
  display: block;
  margin-top: 4px;
  color: var(--text-muted);
  font-size: 12px;
}
.pack__button {
  padding: 6px 14px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: transparent;
  color: var(--text-primary);
  font-size: 13px;
  cursor: pointer;
}
.pack__button:disabled {
  cursor: default;
  color: var(--text-muted);
}
</style>
