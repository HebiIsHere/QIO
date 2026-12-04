<script setup lang="ts">
/**
 * 设置 →「工具与权限」里的权限模式段（R9 契约 §1 + PDF 13）。
 *
 * 规则：
 * 1. 三档（只读 / 受限 / 完全无限制）用**同一组列**（读取 / 修改 / 审批）对齐；
 *    窄窗按同一顺序堆叠。选中态用 radio 表达当前模式，不再常驻复述「当前模式：…」；
 * 2. 切换必须由用户确认：点另一档先弹 QConfirm，列出目标档的修改能力、审批变化与生效边界；
 *    只有确认后才 PUT /api/security/mode（user_confirmed=true，见 services/security.ts）；
 *    Esc / 取消 / 焦点移动 / 误触都不写入；
 * 3. 方向按 PERMISSION_MODES（read_only → restricted → unrestricted）判断，提高与收紧用不同措辞；
 * 4. 载入失败、保存中、待确认期间基线改变：不写入、如实提示（重新读取 / 重新核对）；
 * 5. 选中态只反映**服务端接受**的模式；失败保留原模式与真实原因；
 * 6. 旧值映射与兼容旧接口收进按需诊断；系统权限边界只写一次，受限子进程不是安全沙箱。
 */
import { computed, ref, watch } from "vue";
import { useSecurityStore } from "../../stores/security";
import {
  LEGACY_MODE_MAP,
  LEGACY_VALUE_LABELS,
  PERMISSION_MODES,
  PERMISSION_MODE_FACTS,
  PERMISSION_MODE_LABELS,
  PERMISSION_MODE_SAFETY_NOTE,
  permissionModeSwitchNote,
  type PermissionMode,
} from "../../services/security";
import QConfirm from "../ui/QConfirm.vue";

const security = useSecurityStore();

/** 本次刚成功的切换说明（切换后仍能看到「已生效/沿用」的边界） */
const switchNote = ref("");
/** 待确认的目标（null = 没有确认框） */
const pendingMode = ref<PermissionMode | null>(null);
/** 发起确认时的基线模式：确认期间基线变了就不能继续按旧结论写 */
const pendingFrom = ref<PermissionMode | null>(null);
/** 待确认期间基线变化 / 重新读取：这次切换没有提交 */
const staleNotice = ref("");

const pendingOpen = computed(() => pendingMode.value !== null);

function modeRank(mode: PermissionMode): number {
  return PERMISSION_MODES.indexOf(mode);
}

const pendingIsEscalation = computed(() => {
  if (!pendingMode.value || !pendingFrom.value) return false;
  return modeRank(pendingMode.value) > modeRank(pendingFrom.value);
});

const confirmTitle = computed(() => {
  const to = pendingMode.value;
  if (!to) return "";
  return (pendingIsEscalation.value ? "提高权限到「" : "收紧权限到「") + PERMISSION_MODE_LABELS[to] + "」？";
});

/**
 * 确认框必须说清两件事：**新增能力**（修改/审批会变成什么）与**审批变化**，
 * 以及切换的真实生效边界（新操作立即生效；已开始的执行沿用开始权限；等待中的审批不自动批准）。
 */
const confirmDetail = computed(() => {
  const to = pendingMode.value;
  const from = pendingFrom.value;
  if (!to || from === null) return "";
  const facts = PERMISSION_MODE_FACTS[to];
  const direction =
    "方向：" + PERMISSION_MODE_LABELS[from] + " → " + PERMISSION_MODE_LABELS[to] + "。";
  return (
    direction +
    "修改能力：" + facts.write +
    " 审批变化：" + facts.approval +
    " 读取范围：" + facts.read +
    " 生效边界：" + permissionModeSwitchNote(from, to) +
    " 只有点「确认切换」才会提交（带 user_confirmed=true）；按 Esc 或取消不会改变任何设置。"
  );
});

const busy = computed(() => security.saving || security.loading || !security.loaded);

const statusText = computed(() => {
  if (security.loading) return "正在读取当前模式…";
  if (!security.loaded) return "尚未读取当前模式；请先重新读取再切换。";
  if (security.saving) return "正在保存…（保存期间不能再次切换）";
  return "";
});

const canReload = computed(() => !security.loading && (!security.loaded || Boolean(security.error)));

const legacyText = computed(() => {
  const value = security.legacyValue;
  if (!value) return "";
  const mapped = LEGACY_MODE_MAP[value] ? PERMISSION_MODE_LABELS[LEGACY_MODE_MAP[value]] : "";
  const label = LEGACY_VALUE_LABELS[value] ?? "旧值：" + value;
  if (security.compat) {
    return "当前读取的是旧设置接口的值「" + value + "」（" + label + "）；按新语义展示为「" + security.currentLabel + "」" +
      (mapped ? "（旧值映射：" + value + " → " + mapped + "）" : "");
  }
  return "兼容旧客户端的等价旧值：" + value + "（" + label + "）→ " + security.currentLabel;
});

function factsId(mode: PermissionMode): string {
  return "perm-mode-facts-" + mode;
}

/** 点另一档：只登记待确认，不写入。 */
function choose(mode: PermissionMode) {
  if (security.saving || security.loading || !security.loaded || mode === security.mode) return;
  staleNotice.value = "";
  pendingFrom.value = security.mode;
  pendingMode.value = mode;
}

function cancelPending() {
  pendingMode.value = null;
  pendingFrom.value = null;
}

/** 用户确认之后才写入；确认期间基线变了就取消这次写入并要求重新核对。 */
function confirmPending() {
  const to = pendingMode.value;
  const from = pendingFrom.value;
  pendingMode.value = null;
  pendingFrom.value = null;
  if (!to || from === null) return;
  if (!security.loaded || security.loading || security.saving || security.mode !== from) {
    staleNotice.value = "当前模式在确认期间发生了变化，这次切换没有提交；请重新核对后再选择。";
    return;
  }
  switchNote.value = permissionModeSwitchNote(from, to);
  void security
    .changeMode(to)
    .then(() => {
      // 成功：说明保留（它讲的是真实生效边界，不是「正在切换」）
      switchNote.value = permissionModeSwitchNote(from, security.mode);
    })
    .catch(() => {
      // 失败：store.error 已有原因；选中态保留在服务端接受的模式上
      switchNote.value = "";
    });
}

/**
 * 载入失败 / 正在保存 / 待确认期间基线改变：取消这次确认，不写入。
 * 基线变化只能来自服务端事实（applyMode/重新读取），所以这里不猜原因，只要求重新核对。
 */
watch(
  () => [security.mode, security.loaded, security.loading, security.saving] as const,
  () => {
    if (!pendingMode.value) return;
    const from = pendingFrom.value;
    if (
      !security.loaded ||
      security.loading ||
      security.saving ||
      security.mode !== from
    ) {
      pendingMode.value = null;
      pendingFrom.value = null;
      staleNotice.value = "当前模式或读取状态在确认期间发生了变化，这次切换没有提交；请重新核对后再选择。";
    }
  },
);

/**
 * 读取动作只由**用户操作**触发（打开设置页后点「重新读取」，或 App 启动时的唯一一次恢复）。
 * 组件挂载不自动发请求：权限模式是全局状态，重复读取没有意义，还会在多实例挂载时互相干扰。
 */
function reload() {
  if (!security.loading) void security.load();
}
</script>

<template>
  <section class="sec perm-mode" data-im="permission-mode-settings">
    <h2>权限模式</h2>

    <p v-if="statusText" class="perm-status" data-im="permission-mode-status">
      <span>{{ statusText }}</span>
      <button
        v-if="canReload"
        type="button"
        class="reload-btn"
        data-im="permission-mode-reload"
        @click="reload"
      >重新读取</button>
    </p>

    <p v-if="staleNotice" class="perm-stale" role="status" data-im="permission-mode-stale">
      {{ staleNotice }}
    </p>

    <!--
      三档共用同一组列：读取 / 修改 / 审批。
      宽窗用同一套 grid 模板对齐；窄窗（≤900px，与设置页导航同断点）按同一顺序堆叠，
      每格补回「读取 / 修改 / 审批」标签，读屏描述仍然关联到对应选项。
    -->
    <div
      class="pm-table"
      role="radiogroup"
      aria-label="权限模式（只有你的选择能修改）"
      :aria-busy="busy ? 'true' : undefined"
      data-im="permission-mode-options"
    >
      <div class="pm-row pm-row--head" aria-hidden="true">
        <span class="pm-head-name">模式</span>
        <span class="pm-head-col">读取</span>
        <span class="pm-head-col">修改</span>
        <span class="pm-head-col">审批</span>
      </div>
      <button
        v-for="mode in PERMISSION_MODES"
        :key="mode"
        type="button"
        class="pm-row pm-option"
        :class="{ selected: security.loaded && security.mode === mode }"
        role="radio"
        :aria-checked="security.loaded && security.mode === mode"
        :aria-describedby="factsId(mode)"
        :data-mode="mode"
        :data-selected="security.loaded && security.mode === mode ? '1' : '0'"
        :disabled="busy"
        @click="choose(mode)"
      >
        <span class="pm-name">
          {{ PERMISSION_MODE_LABELS[mode] }}
          <span v-if="mode === 'restricted'" class="mode-tag">默认</span>
        </span>
        <span :id="factsId(mode)" class="pm-facts" :data-mode-facts="mode">
          <span class="pm-fact" data-fact="read">
            <span class="pm-fact__label">读取</span>
            <span class="pm-fact__text">{{ PERMISSION_MODE_FACTS[mode].read }}</span>
          </span>
          <span class="pm-fact" data-fact="write">
            <span class="pm-fact__label">修改</span>
            <span class="pm-fact__text">{{ PERMISSION_MODE_FACTS[mode].write }}</span>
          </span>
          <span class="pm-fact" data-fact="approval">
            <span class="pm-fact__label">审批</span>
            <span class="pm-fact__text">{{ PERMISSION_MODE_FACTS[mode].approval }}</span>
          </span>
        </span>
      </button>
    </div>

    <p v-if="switchNote" class="switch-note" role="status" data-im="permission-mode-switch-note">
      {{ switchNote }}
    </p>
    <p v-if="security.error" class="msg err" role="alert" data-im="permission-mode-error">
      {{ security.error }}
    </p>

    <!-- 旧配置值不再作为常驻展示：只放在诊断里，需要排查时才展开。 -->
    <details
      v-if="security.loaded && (security.legacyValue || security.compat)"
      class="perm-diag"
      data-im="permission-mode-diagnostics"
    >
      <summary>
        诊断信息
        <span v-if="security.compat" class="compat-tag">兼容旧接口</span>
      </summary>
      <p v-if="legacyText" class="legacy mono" data-im="permission-mode-legacy">{{ legacyText }}</p>
      <p class="diag-line">
        权限模式接口：{{ security.compat ? "旧设置接口（兼容读取，未知旧值按受限模式处理）" : "GET /api/security/mode" }}
      </p>
    </details>

    <!-- 唯一一段系统权限边界说明：受限子进程不是安全沙箱（不重复第二遍）。 -->
    <p class="safety-note" data-im="permission-mode-safety-note">{{ PERMISSION_MODE_SAFETY_NOTE }}</p>

    <!-- 切换确认：复用统一确认层 + modalArbiter；Esc/取消不写入，关闭后焦点还给触发选项。 -->
    <QConfirm
      :open="pendingOpen"
      :title="confirmTitle"
      :detail="confirmDetail"
      confirm-text="确认切换"
      cancel-text="取消"
      :tone="pendingIsEscalation ? 'danger' : 'normal'"
      variant="layer"
      title-id="qio-permission-confirm-title"
      @confirm="confirmPending"
      @cancel="cancelPending"
    />
  </section>
</template>

<style scoped>
.perm-status {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 0 8px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}
.perm-stale {
  margin: 0 0 8px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--warning);
}
.reload-btn {
  font: inherit;
  font-size: 11px;
  color: var(--link);
  background: transparent;
  border: 0;
  border-radius: 0;
  padding: 2px 0;
  height: auto;
  cursor: pointer;
}
.reload-btn:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.compat-tag {
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--text-muted);
}

/* 三档共用同一套列模板：读取 / 修改 / 审批 在每一档都落在同一列上 */
.pm-table {
  display: flex;
  flex-direction: column;
  margin: 6px 0 4px;
}
.pm-row {
  display: grid;
  grid-template-columns: minmax(104px, 0.72fr) repeat(3, minmax(0, 1.5fr));
  column-gap: 16px;
  align-items: start;
}
.pm-row--head {
  padding: 0 0 6px 14px;
  font-size: 11px;
  color: var(--text-muted);
}
.pm-head-col { line-height: 1.4; }
.pm-option {
  position: relative;
  width: 100%;
  text-align: left;
  font: inherit;
  color: var(--text-primary);
  background: none;
  border: 0;
  border-radius: 0;
  padding: 10px 0 12px 14px;
  cursor: pointer;
}
.pm-option + .pm-option { border-top: 1px solid var(--border-subtle); }
.pm-option::before {
  content: "";
  position: absolute;
  left: 0;
  top: 17px;
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--accent);
  opacity: 0;
  transform: scale(0.6);
  transition: opacity var(--mo-1-state) var(--ease-1), transform var(--mo-1-state) var(--ease-1);
}
.pm-option:hover:not(:disabled) .pm-name { color: var(--text-strong); }
.pm-option:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 3px; border-radius: 4px; }
.pm-option.selected::before { opacity: 1; transform: scale(1); }
.pm-option.selected .pm-name { color: var(--link); }
.pm-option:disabled { opacity: 0.65; cursor: default; }
.pm-name {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 13.5px;
  color: var(--text-strong);
  line-height: 1.5;
}
.mode-tag {
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--text-muted);
}
/* 宽窗：事实容器自身不占格，三个事实分别落进共用列 */
.pm-facts { display: contents; }
.pm-fact {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}
/* 宽窗列头已经写了标签；这里只留给读屏（读屏描述仍能读出「读取 / 修改 / 审批」） */
.pm-fact__label {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}
.pm-fact__text { min-width: 0; overflow-wrap: anywhere; }

/* 窄窗：同一顺序堆叠（读取 → 修改 → 审批），标签回到可见位置 */
@media (max-width: 900px) {
  .pm-row--head { display: none; }
  .pm-option {
    grid-template-columns: minmax(0, 1fr);
    row-gap: 6px;
    padding-left: 12px;
  }
  .pm-facts { display: flex; flex-direction: column; gap: 4px; }
  .pm-fact { flex-direction: row; gap: 8px; }
  .pm-fact__label {
    position: static;
    width: auto;
    height: auto;
    margin: 0;
    clip-path: none;
    flex: 0 0 2.5em;
    font-size: 11px;
    color: var(--text-muted);
  }
}

.legacy {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.perm-diag {
  margin: 8px 0 0;
  font-size: 11.5px;
  color: var(--text-muted);
}
.perm-diag summary {
  cursor: pointer;
  color: var(--text-secondary);
}
.perm-diag .diag-line {
  margin: 6px 0 0;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
/* 切换后的提示：只留文字与语义色 */
.switch-note {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}
.safety-note {
  margin: 10px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-muted);
}
.msg.err {
  color: var(--danger);
  font-size: 12px;
  margin: 8px 0 0;
}
</style>
