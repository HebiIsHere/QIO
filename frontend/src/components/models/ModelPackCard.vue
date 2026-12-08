<script setup lang="ts">
/**
 * 语义检索模型包（M2-3）：设置页「模型与服务」里的一个小块。
 *
 * 只做三件事：显示当前状态、触发安装、显示进度。
 * 失败一律把壳的原始错误按需展开（不猜原因），并且不影响其它设置。
 *
 * 状态都来自真实回执，不预演：
 * - 状态来自 readModelPackStatus（本地文件事实）；
 * - 下载中是 listenModelPackProgress 的真实进度事件；
 * - 安装/迁移后的「是否需要重启」以 installModelPack 的原回执为准
 *   （already-ready = 没动过、无需重启；migrated / downloaded = 本次有变化，重启后生效）。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  installModelPack,
  listenModelPackProgress,
  readModelPackStatus,
  type ModelPackOutcome,
  type ModelPackProgress,
  type ModelPackStatus,
} from "../../services/modelPack";
import { reloadLocalModel } from "../../services/localModel";

const status = ref<ModelPackStatus | null>(null);
const busy = ref(false);
const error = ref<string | null>(null);
const progress = ref<ModelPackProgress | null>(null);
const installed = ref(false);
/** 最近一次安装的真实回执（只用于如实解释这次做了什么、要不要重启）。 */
const outcome = ref<ModelPackOutcome | null>(null);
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
      return "未下载：首次使用语义检索前需要下载一次模型包";
    case "downloading":
      return "正在下载模型包…";
    case "paused":
      return "上次下载中断：断点已保留，可以继续";
    case "failed":
      return "上次下载失败：可以重试";
    case "no-manifest":
      return "本次构建没有附带模型包清单，语义检索不可用";
    case "invalid-manifest":
      return "模型包清单不合法，语义检索不可用";
    case "preview":
      return status.value.detail;
    default:
      return status.value.detail;
  }
});

const RETRYABLE_STATES = ["not-ready", "paused", "failed"];
const canInstall = computed(
  () => !busy.value && RETRYABLE_STATES.includes(status.value?.state ?? ""),
);

/** 热接是否成功：成功就明确说「无需重启」，失败才给重启这一条退路。 */
const activated = ref(false);

/** 安装回执 + 热接结果决定口径；没有回执时不冒充完成了什么。 */
const restartText = computed(() => {
  if (!installed.value) return "";
  const reason = outcome.value?.reason ?? "";
  if (activated.value) return "已启用语义检索（本机推理），无需重启。";
  if (reason === "already-ready") return "模型包已经就位，无需重启（后端暂未启用，下次启动重试）。";
  if (reason === "migrated") return "模型包已从安装目录迁移完成；重启 QIO 后语义检索生效。";
  return "已下载完成；重启 QIO 后语义检索生效。";
});

/** 大小 / 版本 / 原始错误都放「技术详情」按需展开，主界面只留结论与动作。 */
const sizeText = computed(() => {
  const bytes = outcome.value?.bytes_used;
  if (!bytes) return "";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
});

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
        detail: "浏览器预览里没有桌面壳：模型包由安装版管理，不能在这里下载。",
        downloaded: 0,
        total: 0,
        error: "",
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
  outcome.value = null;
  try {
    const reply = await installModelPack();
    outcome.value = reply;
    // already-ready 也是真实回执：模型已就位、本次没有变化 —— 显示「无需重启」，
    // 不因为没有写入就假装什么都没发生。
    installed.value =
      reply.installed || reply.reason === "migrated" || reply.reason === "already-ready";
    await refresh();
    // 下完不等于可用：立刻热接后端，成功就不用重启（失败时退回「重启后生效」）。
    activated.value = false;
    if (status.value?.ready) {
      try {
        const live = await reloadLocalModel();
        activated.value = Boolean(live.enabled);
      } catch {
        activated.value = false;
      }
    }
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
    <p class="pack__state" data-testid="model-pack-state" :aria-busy="busy">
      {{ busy ? "正在下载模型包…" : stateText }}
    </p>
    <p v-if="status && status.state === 'not-ready'" class="pack__hint">
      模型包约 55MB，从 QIO 自己的下载源获取并在本机运行；校验通过后才会启用。
    </p>
    <p v-if="installed" class="pack__ok" data-testid="model-pack-installed">
      {{ restartText }}
    </p>
    <p v-if="error" class="pack__error" role="alert" data-testid="model-pack-error">
      安装失败：{{ busy ? "" : "可以重试；原始错误见下方技术详情。" }}
    </p>
    <div v-if="busy" class="pack__progress" data-testid="model-pack-progress">
      <div class="pack__bar" :style="{ width: (percent ?? 0) + '%' }"></div>
      <span class="pack__progress-text mono">{{ progressText || "准备中…" }}</span>
    </div>
    <button
      v-if="status && RETRYABLE_STATES.includes(status.state)"
      type="button"
      class="pack__button"
      :disabled="!canInstall"
      data-testid="model-pack-install"
      :aria-busy="busy"
      @click="start"
    >
      {{ busy ? "正在下载…" : error ? "重试下载" : "下载模型包" }}
    </button>

    <details v-if="status" class="pack__details" data-testid="model-pack-details">
      <summary>技术详情</summary>
      <dl class="pack__facts">
        <template v-if="status.state === 'ok' || status.state === 'not-ready'">
          <dt>模型</dt><dd>{{ status.name || "—" }}（{{ status.variant || "—" }}）</dd>
          <dt>版本标识</dt><dd class="mono">{{ status.version || "—" }}</dd>
        </template>
        <dt>状态</dt><dd>{{ status.detail || status.state }}</dd>
        <template v-if="outcome">
          <dt>本次安装</dt>
          <dd>
            {{ outcome.reason }}<span v-if="outcome.source">（来源：{{ outcome.source }}）</span>
          </dd>
          <dt v-if="sizeText">本次读取</dt><dd v-if="sizeText" class="mono">{{ sizeText }}</dd>
        </template>
        <template v-if="error">
          <dt>原始错误</dt><dd class="pack__raw mono">{{ error }}</dd>
        </template>
      </dl>
    </details>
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
.pack__details {
  width: 100%;
  font-size: 11.5px;
  color: var(--text-muted);
}
.pack__details summary {
  cursor: pointer;
  width: fit-content;
  color: var(--text-secondary);
}
.pack__facts {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 4px 12px;
  margin: 6px 0 0;
}
.pack__facts dt {
  color: var(--text-muted);
}
.pack__facts dd {
  margin: 0;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.pack__raw {
  color: var(--danger);
}
</style>
