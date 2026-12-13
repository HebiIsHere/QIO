<script setup lang="ts">
/**
 * 记忆与整理：记忆分段（按组保存）、后台整理（即时）、立即整理（QConfirm），
 * 「高级选项」里的单轮迭代上限与输出 token 预算（即时）。
 *
 * 为什么记忆分段改成按组保存：轮数与单段长度是同一个决策（一段能装多少），
 * 分开即时保存会让「刚改的轮数」在长度保存失败时停在一个半生效的状态。
 * 草稿保存在本组件里（v-show 常驻），切分类 / 搜索定位 / 宽窄切换都不会丢；
 * 离开设置页即随组件卸载丢弃（§5：不自动保存、不弹询问）。
 */
import { onMounted, ref } from "vue";
import QNumber from "../../../components/ui/QNumber.vue";
import QSelect from "../../../components/ui/QSelect.vue";
import QConfirm from "../../../components/ui/QConfirm.vue";
import {
  api,
  type MaintenanceKnowledgeRunResult,
  type MaintenanceRunResponse,
} from "../../../services/api";
import {
  useGroupDraft,
  useQioSettingsSave,
} from "../../../composables/useQioSettingsSave";
import { patchEffectiveFacts } from "../effectiveFacts";
import SettingRow from "../shell/SettingRow.vue";
import AdvGroup from "../shell/AdvGroup.vue";
import GroupSaveBar from "../shell/GroupSaveBar.vue";

const save = useQioSettingsSave("memory");
const { notice } = save;

/* ---------------- 记忆分段（按组保存） ---------------- */
const TIER_PRESETS = ["5", "10", "15"];
const tierOptions = [
  { value: "5", label: "短（5 轮）" },
  { value: "10", label: "标准（10 轮）" },
  { value: "15", label: "长（15 轮）" },
  { value: "custom", label: "自定义" },
];

const fragment = useGroupDraft<{ tier: string; customTurns: number; maxTokens: number }>({
  initial: { tier: "10", customTurns: 10, maxTokens: 4096 },
  validate: (values) => {
    if (values.tier === "custom") {
      if (!Number.isInteger(values.customTurns) || values.customTurns < 1 || values.customTurns > 30) {
        return "自定义轮数需在 1-30 之间";
      }
    }
    if (
      !Number.isInteger(values.maxTokens) ||
      values.maxTokens < 2000 ||
      values.maxTokens > 200000
    ) {
      return "单段长度需在 2000-200000 之间";
    }
    return null;
  },
  commit: async (values) => {
    const turns = values.tier === "custom" ? values.customTurns : Number(values.tier);
    const result = await api.updateMemorySettings({
      fragment_max_turns: turns,
      fragment_max_tokens: values.maxTokens,
    });
    return {
      tier: TIER_PRESETS.includes(String(result.fragment_max_turns))
        ? String(result.fragment_max_turns)
        : "custom",
      customTurns: result.fragment_max_turns,
      maxTokens: result.fragment_max_tokens,
    };
  },
  failure: "保存记忆分段",
});

function tierLabel(tier: string, customTurns: number): string {
  if (tier !== "custom") {
    return `${tier} 轮`;
  }
  return `${customTurns} 轮（自定义）`;
}

async function onSaveFragment(): Promise<void> {
  const ok = await fragment.save();
  if (!ok) return;
  patchEffectiveFacts({
    memoryTurns: fragment.values.tier === "custom" ? fragment.values.customTurns : Number(fragment.values.tier),
    memoryTokens: fragment.values.maxTokens,
  });
  save.setNotice(
    "ok",
    `记忆分段已保存：${tierLabel(fragment.values.tier, fragment.values.customTurns)} · 单段 ${fragment.values.maxTokens}`,
  );
}

function onCancelFragment(): void {
  fragment.cancel();
  save.setNotice("info", "已放弃记忆分段里未保存的修改");
}

async function loadMemorySettings(): Promise<void> {
  const revisionAtStart = fragment.revision.value;
  const savedAtStart = fragment.savedRevision.value;
  try {
    const s = await api.getMemorySettings();
    // F14：这是**初始读取**，不是权威覆盖。已有更新的保存结果 / 保存还在途时，
    // 迟到的读取不得覆盖较新的保存值与生效摘要。
    // 已有更新的保存成功 → 旧加载值无关紧要，整体跳过。
    if (fragment.savedRevision.value !== savedAtStart) return;
    const savedTier = TIER_PRESETS.includes(String(s.fragment_max_turns))
      ? String(s.fragment_max_turns)
      : "custom";
    const values = {
      tier: savedTier,
      customTurns: s.fragment_max_turns,
      maxTokens: s.fragment_max_tokens,
    };
    if (fragment.saving.value || fragment.revision.value !== revisionAtStart) {
      // 用户已经在编辑 / 保存还在途：保留输入与保存，但取消必须回到服务端实际保存值
      // （返修 4）；保存期间返回时也先记下这个真实基线，随后保存失败仍能取消回它（返修 2）。
      // adoptBaseline 不清错误、不作废在途保存：保存成功会覆盖基线，失败则保留错误（返修 3）。
      fragment.adoptBaseline(values);
      return;
    }
    fragment.reset(values);
    patchEffectiveFacts({ memoryTurns: s.fragment_max_turns, memoryTokens: s.fragment_max_tokens });
  } catch (e) {
    save.setNotice("err", `加载记忆分段失败：${(e as Error).message}`);
  }
}

/* ---------------- 后台整理（即时保存） ---------------- */
const maintenanceEnabled = ref(true);
const maintenanceInterval = ref(24);
/** 最近一次已保存（或刚加载）的后台整理真值：失败回滚与取消都用它，不用用户刚敲的值（返修 1） */
const maintenanceSaved = ref({ enabled: true, interval: 24 });
/** 用户对后台整理做过几次修改/保存：迟到的初始读取按这个计数判断是否已被更新的选择取代（F14） */
let maintenanceTouched = 0;

async function loadMaintenanceSettings(): Promise<void> {
  const touchedAtStart = maintenanceTouched;
  try {
    const s = await api.getMaintenanceSettings();
    if (maintenanceTouched !== touchedAtStart) return;
    maintenanceSaved.value = { enabled: s.enabled, interval: s.interval_hours };
    maintenanceEnabled.value = s.enabled;
    maintenanceInterval.value = s.interval_hours;
    patchEffectiveFacts({
      maintenanceEnabled: s.enabled,
      maintenanceInterval: s.interval_hours,
    });
  } catch (e) {
    save.setNotice("err", `加载后台整理设置失败：${(e as Error).message}`);
  }
}

function toggleMaintenance(): void {
  const next = !maintenanceEnabled.value;
  maintenanceTouched += 1;
  void save.saveNow<{ enabled: boolean; interval_hours: number }>({
    // F08：同一分区的不同设置各有身份，互不作废在途保存。
    key: "memory.maintenance.enabled",
    pending: "正在保存后台整理开关…",
    optimistic: () => {
      maintenanceEnabled.value = next;
    },
    commit: () => api.updateMaintenanceSettings({ enabled: next }),
    // 真实保存值：只在这次写入序号比上次已记录的成功更新时记录（迟到成功不回退）。
    trackSaved: (server) => {
      maintenanceSaved.value = {
        enabled: server.enabled,
        interval: maintenanceSaved.value.interval,
      };
    },
    // F08：这次保存只拥有「开关」这一个设置；响应里附带的其它字段可能来自更早的请求，
    // 不能拿它覆盖另一个设置在途/已成功的选择。
    apply: (server) => {
      maintenanceEnabled.value = server.enabled;
      patchEffectiveFacts({ maintenanceEnabled: server.enabled });
    },
    rollback: () => {
      // 返回「实际保存值」而不是提交瞬间的值：连续保存前成功后失败时可能是 30（返修 1）。
      maintenanceEnabled.value = maintenanceSaved.value.enabled;
    },
    success: (server) =>
      `后台整理已保存：${server.enabled ? "开启" : "关闭"}（每 ${server.interval_hours} 小时）`,
    failure: "保存后台整理开关",
  });
}

function onMaintenanceIntervalInput(value: number | null): void {
  maintenanceTouched += 1;
  maintenanceInterval.value = value ?? 0;
}

function onMaintenanceIntervalChange(value: number | null): void {
  const next = value ?? 0;
  maintenanceInterval.value = next;
  maintenanceTouched += 1;
  void save.saveNow<{ enabled: boolean; interval_hours: number }>({
    key: "memory.maintenance.interval",
    pending: "正在保存整理间隔…",
    commit: () => api.updateMaintenanceSettings({ interval_hours: next }),
    trackSaved: (server) => {
      maintenanceSaved.value = {
        enabled: maintenanceSaved.value.enabled,
        interval: server.interval_hours,
      };
    },
    apply: (server) => {
      maintenanceInterval.value = server.interval_hours;
      patchEffectiveFacts({ maintenanceInterval: server.interval_hours });
    },
    rollback: () => {
      // 回到「已记录的真实保存值」：30、40 都成功（真实 40）后提交 50 失败时恢复 40；
      // 30 成功、40 失败时恢复 30（返修 1 / 返修三 1）。
      maintenanceInterval.value = maintenanceSaved.value.interval;
    },
    success: (server) => `整理间隔已保存：每 ${server.interval_hours} 小时`,
    failure: "保存整理间隔",
  });
}

/** 立即整理是真实后台动作：先确认（说明影响与不可撤销边界），再执行。 */
const pendingRun = ref(false);
/** 启动请求在途：按钮显示「正在启动…」，不把用户点击当成已经启动。 */
const maintenanceRunning = ref(false);
function askRunMaintenance(): void {
  if (maintenanceRunning.value) return;
  pendingRun.value = true;
}

/** 批次状态 → 用户能核对的中文（状态值来自真实批次记录，不另造）。 */
const MAINTENANCE_BATCH_STATUS: Record<string, string> = {
  completed: "已完成",
  partial: "部分完成",
  failed: "失败",
};

/** 批次的可读指代：有真实 batch_id 才报，没有就什么都不说（不编造批次号）。 */
function batchIdText(knowledge: MaintenanceKnowledgeRunResult): string {
  const id = String(knowledge.batch_id || "").trim();
  return id ? `批次 ${id}` : "";
}
function batchSuffix(knowledge: MaintenanceKnowledgeRunResult): string {
  const text = batchIdText(knowledge);
  return text ? `（${text}）` : "";
}

/**
 * 把真实执行结论翻译成一句准确提示（QIO 0.3.8 #6）。
 *
 * 以前无论后端做了什么都说「后台整理已启动」——用户看到「已启动」，待处理项没少、
 * 整理记录还是 0。现在按后端**真实原因**分开说：受理 / 已有一批在跑 / 没有可整理的
 * 内容 / 执行成功 / 执行失败（失败保留可重试的处理位置）。界面不越过回执自己下结论。
 */
function reportMaintenanceRun(result: MaintenanceRunResponse): void {
  const knowledge = result.knowledge;
  if (!knowledge) {
    // 旧后端只有 started 这一层事实：如实说启动/未启动，不冒充「已有批次」。
    save.setNotice(
      "info",
      result.started ? "后台整理已启动（后台执行）" : "后台整理未启动",
    );
    return;
  }
  const reason = knowledge.reason ?? null;
  const retry = () => {
    void runMaintenanceNow();
  };
  if (reason === "shutting_down") {
    save.setNotice("err", "整理服务正在关闭：本次没有启动，稍后可以重试。", undefined, { retry });
    return;
  }
  if (reason === "unavailable") {
    save.setNotice("err", "这次整理没有执行", undefined, {
      detail: knowledge.error || undefined,
      retry,
    });
    return;
  }
  if (reason === "already_running") {
    save.setNotice(
      "info",
      `已有一批整理在运行${batchSuffix(knowledge)}：本次没有重复启动，可以在星球 → 整理记录查看进度。`,
    );
    return;
  }
  if (reason === "no_pending") {
    save.setNotice("info", "没有可整理的内容：当前没有待处理的资料变更。");
    return;
  }
  if (reason === "running") {
    save.setNotice(
      "info",
      `整理已受理，正在后台运行${batchSuffix(knowledge)}；稍后可在星球 → 整理记录查看结果。`,
    );
    return;
  }
  if (reason === "cancelled") {
    save.setNotice("err", "整理在确认结果前被取消（关闭流程）：处理位置保留，可以重试。", undefined, {
      detail: knowledge.error || undefined,
      retry,
    });
    return;
  }
  if (reason === "failed" || knowledge.status === "failed" || !knowledge.ok) {
    save.setNotice("err", "这次整理没有完成", undefined, {
      detail: knowledge.error || undefined,
      retry,
    });
    return;
  }
  // 执行成功（completed / partial）：说清批次与真实结果，并指明记录位置与恢复入口。
  const status = String(knowledge.status || "completed");
  const statusText = MAINTENANCE_BATCH_STATUS[status] || status;
  const parts = [`整理${statusText}`];
  const batch = batchIdText(knowledge);
  if (batch) parts.push(batch);
  parts.push(`生效 ${Number(knowledge.applied ?? 0)} 条`);
  if (Number(knowledge.asked ?? 0) > 0) parts.push(`新增提问 ${Number(knowledge.asked)} 条`);
  if (Number(knowledge.rejected ?? 0) > 0) parts.push(`未采纳 ${Number(knowledge.rejected)} 条`);
  save.setNotice(
    "ok",
    `${parts.join(" · ")}；可在星球 → 整理记录查看，成功批次可以进入恢复预览。`,
  );
}

async function runMaintenanceNow(): Promise<void> {
  pendingRun.value = false;
  maintenanceRunning.value = true;
  try {
    reportMaintenanceRun(await api.runMaintenance());
  } catch (e) {
    save.setNotice("err", "启动后台整理失败", undefined, {
      detail: (e as Error).message,
      retry: () => {
        void runMaintenanceNow();
      },
    });
  } finally {
    maintenanceRunning.value = false;
  }
}

/* ---------------- 高级选项：对话深度（即时保存） ---------------- */
const loopMaxIterations = ref(128);
const loopTokenBudget = ref(51200);
/** 最近一次已保存（或刚加载）的对话深度真值：失败回滚用它（返修 1） */
const loopSaved = ref({ maxIterations: 128, outputTokenBudget: 51200 });
/** 用户对对话深度做过几次修改/保存：同上，迟到的初始读取不得覆盖（F14） */
let loopTouched = 0;

async function loadLoopSettings(): Promise<void> {
  const touchedAtStart = loopTouched;
  try {
    const s = await api.getLoopSettings();
    if (loopTouched !== touchedAtStart) return;
    loopSaved.value = { maxIterations: s.max_iterations, outputTokenBudget: s.output_token_budget };
    loopMaxIterations.value = s.max_iterations;
    loopTokenBudget.value = s.output_token_budget;
    patchEffectiveFacts({ maxIterations: s.max_iterations, outputTokenBudget: s.output_token_budget });
  } catch (e) {
    save.setNotice("err", `加载对话深度失败：${(e as Error).message}`);
  }
}

function applyLoop(server: { max_iterations: number; output_token_budget: number }): void {
  loopSaved.value = {
    maxIterations: server.max_iterations,
    outputTokenBudget: server.output_token_budget,
  };
  loopMaxIterations.value = server.max_iterations;
  loopTokenBudget.value = server.output_token_budget;
  patchEffectiveFacts({
    maxIterations: server.max_iterations,
    outputTokenBudget: server.output_token_budget,
  });
}

function saveLoop(): void {
  const iterations = loopMaxIterations.value;
  const budget = loopTokenBudget.value;
  if (!Number.isInteger(iterations) || iterations < 1 || iterations > 1000) {
    save.setNotice("err", "迭代上限需在 1-1000 之间");
    return;
  }
  if (!Number.isInteger(budget) || budget < 0) {
    save.setNotice("err", "输出预算需为不小于 0 的整数");
    return;
  }
  loopTouched += 1;
  void save.saveNow<{ max_iterations: number; output_token_budget: number }>({
    key: "memory.loop",
    pending: "正在保存对话深度…",
    // 失败回到真实已保存值，而不是用户刚输入的数字或提交瞬间的值（返修 1）。
    rollback: () => {
      loopMaxIterations.value = loopSaved.value.maxIterations;
      loopTokenBudget.value = loopSaved.value.outputTokenBudget;
    },
    commit: () =>
      api.updateLoopSettings({ max_iterations: iterations, output_token_budget: budget }),
    trackSaved: (server) => {
      loopSaved.value = {
        maxIterations: server.max_iterations,
        outputTokenBudget: server.output_token_budget,
      };
    },
    apply: applyLoop,
    success: "对话深度已保存",
    failure: "保存对话深度",
  });
}

function onIterationsInput(value: number | null): void {
  // 实际输入就建立保护：不等失焦/保存，迟到初始读取也不能覆盖未提交输入（返修 3）。
  loopTouched += 1;
  loopMaxIterations.value = value ?? 0;
}
function onBudgetInput(value: number | null): void {
  loopTouched += 1;
  loopTokenBudget.value = value ?? 0;
}

onMounted(() => {
  void loadMemorySettings();
  void loadMaintenanceSettings();
  void loadLoopSettings();
});
</script>

<template>
  <section class="set-section" data-settings-section="memory" aria-label="记忆与整理设置">
    <QConfirm
      :open="pendingRun"
      variant="layer"
      tone="normal"
      title="立即整理记忆与知识？"
      detail="整理将在后台运行，会占用本机资源。开始后无法取消。"
      confirm-text="开始整理"
      cancel-text="取消"
      title-id="settings-maintenance-title"
      @confirm="runMaintenanceNow"
      @cancel="pendingRun = false"
    />

    <header class="set-section__head">
      <h2>后台整理</h2>
    </header>

    <SettingRow
      title="启用后台整理"
      settings-key="memory.maintenance.enabled"
    >
      <button
        type="button"
        class="qio-switch"
        :class="{ on: maintenanceEnabled }"
        role="switch"
        :aria-checked="maintenanceEnabled"
        aria-label="后台整理开关"
        @click="toggleMaintenance"
      ></button>
    </SettingRow>

    <SettingRow
      title="整理间隔"
      :desc="
        maintenanceEnabled
          ? '两次后台整理之间的间隔'
          : '已关闭定期整理：间隔值保留，重新开启后按这个间隔运行'
      "
      settings-key="memory.maintenance.interval"
    >
      <!-- 关闭定期整理后不清值：保留已保存的间隔与搜索 key，就地禁用（重新开启即恢复可用）。 -->
      <QNumber
        class="set-num"
        :model-value="maintenanceInterval"
        :min="1"
        :max="720"
        :disabled="!maintenanceEnabled"
        required
        mono
        label="整理间隔（小时）"
        unit="小时"
        @update:model-value="onMaintenanceIntervalInput"
        @change="onMaintenanceIntervalChange(maintenanceInterval)"
      />
    </SettingRow>

    <!-- 手动整理只有一个入口；确认层说明占用本机资源与「开始后无法取消」。 -->
    <SettingRow
      title="立即整理"
      settings-key="memory.maintenance.run"
    >
      <button
        type="button"
        class="qio-btn"
        data-testid="maintenance-run"
        :disabled="maintenanceRunning"
        :aria-busy="maintenanceRunning"
        @click="askRunMaintenance"
      >
        {{ maintenanceRunning ? "正在启动…" : "立即整理" }}
      </button>
    </SettingRow>

    <AdvGroup id="memory.advanced" label="高级选项" hint="记忆分段、单轮迭代上限与输出 token 预算">
      <p class="set-hint" data-memory-advanced-group="fragment">记忆分段</p>

      <SettingRow
        title="记忆封块分档"
        settings-key="memory.fragment.tier"
      >
        <QSelect
          :options="tierOptions"
          :model-value="fragment.values.tier"
          @update:model-value="(value: string) => (fragment.values.tier = value)"
        />
      </SettingRow>

      <SettingRow
        v-if="fragment.values.tier === 'custom'"
        title="自定义轮数"
        desc="单段最多的对话轮数（用户 + 助手算一轮）"
        settings-key="memory.fragment.custom-turns"
      >
        <QNumber
          class="set-num"
          :model-value="fragment.values.customTurns"
          :min="1"
          :max="30"
          required
          mono
          label="自定义轮数"
          @update:model-value="(value: number | null) => (fragment.values.customTurns = value ?? 0)"
        />
      </SettingRow>

      <SettingRow
        title="单段长度目标"
        desc="内容长度的兜底上限（按估算字符数计）"
        settings-key="memory.fragment.max-tokens"
      >
        <QNumber
          class="set-num"
          :model-value="fragment.values.maxTokens"
          :min="2000"
          :max="200000"
          :step="1000"
          required
          mono
          label="单段长度目标"
          @update:model-value="(value: number | null) => (fragment.values.maxTokens = value ?? 0)"
        />
      </SettingRow>

      <!-- #16：没有改动时不摆一个「已保存」的常驻操作条；有改动 / 在途 / 失败才出现 -->
      <GroupSaveBar
        v-if="fragment.dirty.value || fragment.saving.value || fragment.error.value"
        group="memory.fragment"
        :dirty="fragment.dirty.value"
        :saving="fragment.saving.value"
        :error="fragment.error.value"
        saved-hint="记忆分段已保存"
        @save="onSaveFragment"
        @cancel="onCancelFragment"
      />

      <p class="set-hint" data-memory-advanced-group="loop">对话深度（模型用量）</p>

      <SettingRow
        title="单轮迭代上限"
        desc="每轮任务最多重新决策的次数（1-1000）"
        settings-key="memory.advanced.max-iterations"
      >
        <QNumber
          class="set-num"
          :model-value="loopMaxIterations"
          :min="1"
          :max="1000"
          required
          mono
          label="迭代上限"
          @update:model-value="onIterationsInput"
          @change="saveLoop"
        />
      </SettingRow>

      <SettingRow
        title="输出 token 预算"
        desc="单轮模型输出累计上限（0 表示不限）"
        settings-key="memory.advanced.output-budget"
      >
        <QNumber
          class="set-num"
          :model-value="loopTokenBudget"
          :min="0"
          :max="500000"
          required
          mono
          label="输出预算"
          @update:model-value="onBudgetInput"
          @change="saveLoop"
        />
      </SettingRow>
    </AdvGroup>

    <div v-if="notice" :data-settings-notice="'memory'">
      <p
        class="set-notice"
        :class="notice.kind"
        :role="notice.kind === 'err' ? 'alert' : 'status'"
      >
        {{ notice.text }}
      </p>
      <div class="set-channel-actions">
        <button
          v-if="notice.retry"
          type="button"
          class="qio-btn mini"
          data-settings-action="retry"
          @click="notice.retry()"
        >
          重试
        </button>
        <button
          type="button"
          class="qio-btn mini quiet"
          aria-label="关闭这项提示"
          @click="save.dismissNotice()"
        >
          关闭
        </button>
      </div>
      <details v-if="notice.detail">
        <summary>技术详情</summary>
        <p class="set-notice info mono">{{ notice.detail }}</p>
      </details>
    </div>
  </section>
</template>