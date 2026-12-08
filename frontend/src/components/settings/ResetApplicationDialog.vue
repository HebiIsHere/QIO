<script setup lang="ts">
/**
 * 「重置 QIO」三步确认弹窗。
 *
 * 硬性规则（不可逆操作）：
 * - 前三步关闭弹窗 = 取消；本次确认输入清空，焦点由 QModal 还给入口；
 * - 最终确认之前绝不调用壳；输入框没有回车提交路径；
 * - 最后一步默认聚焦「取消」，只有显式点击「永久重置」才开始；
 * - 执行中禁用关闭，只展示壳推送的真实阶段；
 * - 失败时展示失败阶段与可操作原因，应用重开后也可以从启动状态直接进入此态。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import QInput from "../ui/QInput.vue";
import QModal from "../ui/QModal.vue";
import {
  listenResetProgress,
  startReset,
  type ResetProgress,
  type ResetStatus,
} from "../../services/reset";

const props = withDefaults(
  defineProps<{
    open: boolean;
    /** 启动时发现的未完成重置（失败/中断）；传 null 表示普通入口。 */
    initialState?: ResetStatus | null;
  }>(),
  { initialState: null },
);

const emit = defineEmits<{ close: [] }>();

type Phase = "scope" | "confirm" | "final" | "running" | "failed" | "preflight-failed";

const phase = ref<Phase>("scope");
const confirmText = ref("");
const progress = ref<ResetProgress | null>(null);
const failure = ref("");
const starting = ref(false);
const status = ref<ResetStatus | null>(null);
const cancelFinalRef = ref<HTMLButtonElement | null>(null);
let unlisten: (() => void) | null = null;
let generation = 0;

// 确认文字必须是**看得见**的字符：以前这里是 "重置 QIO"，要求用户输入一个半角空格，
// 全角空格 / 漏空格 / 多一个尾随空格都会让按钮静默变灰（2026-12-08 实测：用户以为按钮坏了）。
// 现在改成无空格的 "重置QIO"，并且比较时忽略一切空白，让旧习惯和输入法差异都能通过。
const CONFIRM_PHRASE = "重置QIO";

/** 去掉所有空白（半角、全角、换行）：确认文字里不要求、也不惩罚不可见字符。 */
function normalizeConfirm(value: string): string {
  return value.replace(/[\s\u3000]+/g, "");
}

const confirmMatches = computed(
  () => normalizeConfirm(confirmText.value) === CONFIRM_PHRASE,
);

/** 用户已经开始输入但还没对上：给一句可行动的原因，而不是让按钮默默变灰。 */
const confirmHint = computed(() => {
  if (!confirmText.value || confirmMatches.value) return "";
  return "请完整输入“重置QIO”（中间的空白会被忽略）";
});

const title = computed(() => {
  switch (phase.value) {
    case "confirm":
      return "确认重置";
    case "final":
      return "永久重置 QIO";
    case "running":
      return "正在重置 QIO";
    case "failed":
      return "重置尚未完成";
    case "preflight-failed":
      return "无法开始重置";
    default:
      return "重置 QIO";
  }
});

const stageLabel = computed(
  () => progress.value?.stageLabel || status.value?.stageLabel || "正在停止后台任务",
);

const failureDetail = computed(
  () => failure.value || status.value?.detail || "重置没有完成。请检查失败阶段后重试。",
);

const dismissible = computed(
  () => phase.value !== "running" && phase.value !== "failed",
);
const tone = computed(() => (phase.value === "final" ? "danger" : "normal"));

async function subscribe(): Promise<void> {
  const mine = ++generation;
  const stop = await listenResetProgress((payload) => {
    if (mine !== generation) return;
    progress.value = payload;
    if (payload.state === "failed" && phase.value === "running") {
      phase.value = "failed";
      failure.value = payload.detail || failure.value;
    }
  });
  if (mine !== generation) {
    // 订阅返回时弹窗已经关闭/重新打开：立即退订，避免旧监听写新状态。
    try {
      stop();
    } catch {
      /* 取消失败不影响界面 */
    }
    return;
  }
  unlisten = stop;
}

function unsubscribe(): void {
  generation += 1;
  const stop = unlisten;
  unlisten = null;
  if (stop) {
    try {
      stop();
    } catch {
      /* 取消失败不影响界面 */
    }
  }
}

function resetLocal(): void {
  phase.value = "scope";
  confirmText.value = "";
  progress.value = null;
  failure.value = "";
  starting.value = false;
  status.value = null;
}

watch(
  () => props.open,
  async (open) => {
    if (open) {
      resetLocal();
      if (props.initialState?.pending) {
        phase.value = "failed";
        status.value = props.initialState;
        failure.value = props.initialState.detail || "";
      }
      await subscribe();
    } else {
      unsubscribe();
      resetLocal();
    }
  },
  { immediate: true },
);

watch(phase, async (value) => {
  if (value !== "final") return;
  await nextTick();
  // 进入最后一步默认聚焦「取消」：连续回车不会落到不可逆按钮上。
  cancelFinalRef.value?.focus();
});

onBeforeUnmount(unsubscribe);

function close(): void {
  if (phase.value === "running") return;
  emit("close");
}

function goConfirm(): void {
  phase.value = "confirm";
  confirmText.value = "";
}

function goFinal(): void {
  if (!confirmMatches.value) return;
  phase.value = "final";
}

function beginRunning(): void {
  phase.value = "running";
  progress.value = {
    state: "running",
    stage: "stopping",
    stageLabel: "正在停止后台任务",
    detail: "正在让当前轮次、后台任务与子进程退出",
  };
  failure.value = "";
}

async function runStart(): Promise<void> {
  starting.value = true;
  try {
    const result = await startReset();
    status.value = result?.status ?? null;
    if (result?.preflight) {
      // 只读预检失败：没有写重置记录，也没有动凭据/文件；关闭后原应用继续可用。
      phase.value = "preflight-failed";
      failure.value = result.detail || "清理范围校验没有通过，未开始重置";
      return;
    }
    if (result?.status?.pending && result.status.state === "running") {
      // 壳仍在执行（正常情况下应用会直接重启，不会走到这里）。
      phase.value = "running";
      return;
    }
    phase.value = "failed";
    failure.value =
      result?.status?.detail || result?.detail || "应用没有按预期重启，请重新打开 QIO 后重试。";
  } catch (err) {
    phase.value = "failed";
    failure.value = err instanceof Error ? err.message : String(err);
  } finally {
    starting.value = false;
  }
}

async function confirmPermanentReset(): Promise<void> {
  if (starting.value || phase.value !== "final") return;
  beginRunning();
  await runStart();
}

async function retry(): Promise<void> {
  if (starting.value || phase.value !== "failed") return;
  beginRunning();
  await runStart();
}
</script>

<template>
  <QModal
    :open="open"
    :title="title"
    modal-id="qio-reset-application"
    :dismissible="dismissible"
    :busy="phase === 'running'"
    :tone="tone"
    width="480px"
    @close="close"
  >
    <div v-if="phase === 'scope'" class="reset-body" data-testid="reset-scope">
      <p class="reset-lede">这会删除本机的对话、板面、记忆、凭据、设置和本地备份。</p>
      <p class="reset-note">
        原始文件，以及导出到 QIO 数据目录之外的文件会保留。重置后无法在本机恢复。
      </p>
    </div>

    <div v-else-if="phase === 'confirm'" class="reset-body" data-testid="reset-confirm">
      <p class="reset-lede">请输入“重置QIO”以确认。</p>
      <QInput
        v-model="confirmText"
        class="reset-confirm-input"
        placeholder="请输入“重置QIO”"
        aria-label="输入重置确认文字"
      />
      <p v-if="confirmHint" class="reset-note reset-hint" data-testid="reset-confirm-hint">
        {{ confirmHint }}
      </p>
    </div>

    <div v-else-if="phase === 'final'" class="reset-body" data-testid="reset-final">
      <p class="reset-lede">重置后无法恢复本机的 QIO 数据。应用将重启并进入首次设置。</p>
    </div>

    <div v-else-if="phase === 'running'" class="reset-body" data-testid="reset-running">
      <p class="reset-stage" role="status">{{ stageLabel }}</p>
      <p v-if="progress?.detail" class="reset-note">{{ progress.detail }}</p>
      <p class="reset-note">请不要关闭应用或断电。完成后 QIO 会自动重启。</p>
    </div>

    <div v-else-if="phase === 'preflight-failed'" class="reset-body" data-testid="reset-preflight-failed">
      <p class="reset-lede">无法开始重置</p>
      <p class="reset-note reset-error">{{ failureDetail }}</p>
      <p class="reset-note">本次没有删除任何数据或凭据，关闭后可以继续使用 QIO。</p>
    </div>

    <div v-else class="reset-body" data-testid="reset-failed">
      <p class="reset-stage" role="status">{{ status?.stageLabel || progress?.stageLabel || "重置未完成" }}</p>
      <p class="reset-note reset-error">{{ failureDetail }}</p>
      <p class="reset-note">应用重新打开后也会显示这个状态，可以继续完成重置。</p>
    </div>

    <template v-if="phase !== 'running'" #footer>
      <template v-if="phase === 'scope'">
          <button class="qio-btn" type="button" @click="close">取消</button>
          <button class="qio-btn primary" type="button" @click="goConfirm">继续</button>
        </template>
        <template v-else-if="phase === 'confirm'">
          <button class="qio-btn" type="button" @click="close">取消</button>
          <button
            class="qio-btn primary reset-next"
            type="button"
            :disabled="!confirmMatches"
            @click="goFinal"
          >
            下一步
          </button>
        </template>
        <template v-else-if="phase === 'final'">
          <button ref="cancelFinalRef" class="qio-btn reset-cancel" type="button" @click="close">
            取消
          </button>
          <button
            class="qio-btn danger-solid reset-permanent"
            type="button"
            @click="confirmPermanentReset"
          >
            永久重置
          </button>
        </template>
      <template v-else-if="phase === 'preflight-failed'">
        <button class="qio-btn reset-close" type="button" @click="close">关闭</button>
        <span class="reset-action-spacer" aria-hidden="true" />
      </template>
      <template v-else>
        <button class="qio-btn primary reset-retry" type="button" @click="retry">
          继续重置
        </button>
      </template>
    </template>
  </QModal>
</template>

<style scoped>
.reset-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  text-align: center;
}
.reset-lede {
  margin: 0;
  color: var(--text-primary);
  font-size: 14px;
  line-height: 1.75;
}
.reset-note {
  margin: 0;
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.7;
}
.reset-stage {
  margin: 0;
  color: var(--text-strong);
  font-size: 15px;
  font-weight: 600;
}
.reset-error {
  color: var(--danger);
  overflow-wrap: anywhere;
}
.reset-confirm-input {
  width: 100%;
}
.reset-hint {
  color: var(--text-secondary);
}
/* 预检失败：按任务书把「关闭」放在底部左侧，右侧留等宽占位，不引入假按钮。 */
.reset-action-spacer {
  flex: 1 1 0;
  min-width: 0;
  max-width: 200px;
  height: 36px;
}
</style>
