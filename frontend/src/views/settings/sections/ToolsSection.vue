<script setup lang="ts">
/**
 * 工具与权限：权限模式（复用既有组件）、工作区根目录、工具记录（开关 + 两个保留期限）、
 * 当前生效参数（收进按需诊断，可按需复制脱敏事实）。
 *
 * 工具记录的两个保留期不是同一件事，界面必须说清：
 * - 输出保留期：到期只清空输出全文，参数、状态、失败原因仍在；
 * - 记录保留期：到期删除整条工具记录（含输出）。
 *
 * PDF 13-14 的保留期限口径（不重写状态机，只改交互）：
 * - 每个字段各有「永久保留 / 保留指定天数」；API 与已保存的 0 = 永久契约不变；
 * - 载入后无改动只显示一份「当前已保存」；改动后才显示「未保存 · 当前已保存 X → 将应用 Y」；
 * - 无效草稿（空 / 0 / 负数 / 非整数 / 超上限）就地校验，不显示「将应用」伪值、不进入确认；
 * - 选「指定天数」只建立草稿；有效 1–3650 天经**显式保存**并确认后才写服务器；
 * - 空、误触、离开、取消、无效数、失焦、暂未加载都不写入（0 只能由「永久保留 + 保存」产生）；
 * - 修改可能即时清理历史数据：确认框说明实际将应用的期限与清理后果，成功提示保留真实清理条数；
 * - 两个字段各自保存 / 各自重试；关闭「保存输出全文」不改动此前期限。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import QInput from "../../../components/ui/QInput.vue";
import QNumber from "../../../components/ui/QNumber.vue";
import QConfirm from "../../../components/ui/QConfirm.vue";
import PermissionModeSettings from "../../../components/security/PermissionModeSettings.vue";
import { api } from "../../../services/api";
import { useSecurityStore } from "../../../stores/security";
import { useQioSettingsSave } from "../../../composables/useQioSettingsSave";
import { effectiveFacts } from "../effectiveFacts";
import { modelFacts } from "../modelFacts";
import { settingsReveal } from "../reveal";
import SettingRow from "../shell/SettingRow.vue";

const save = useQioSettingsSave("tools");
const { notice } = save;
const security = useSecurityStore();

/** 后端契约：保留天数上限（与 backend/src/agent/storage/tool_records.py 的 MAX_RETENTION_DAYS 一致）。 */
const MAX_RETENTION_DAYS = 3650;

/* ---------------- 工作区根目录（失焦即时保存） ---------------- */
const workspaceRoot = ref("");
const workspaceSaved = ref("");
/** 用户是否动过工作区（迟到的初始读取不得覆盖，F14） */
let workspaceTouched = 0;

async function loadComputerSettings(): Promise<void> {
  const touchedAtStart = workspaceTouched;
  try {
    const s = await api.getComputerSettings();
    if (workspaceTouched !== touchedAtStart) return;
    workspaceSaved.value = s.root_dir || "";
    workspaceRoot.value = s.root_dir || "";
  } catch (e) {
    save.setNotice("err", `加载电脑操控设置失败：${(e as Error).message}`, undefined, {
      retry: () => void loadComputerSettings(),
    });
  }
}

function onWorkspaceInput(value: string): void {
  // 实际输入就建立保护：不等失焦/保存，迟到初始读取也不能覆盖未提交输入（返修 3）。
  workspaceTouched += 1;
  workspaceRoot.value = value;
}

function saveWorkspace(): void {
  const next = workspaceRoot.value.trim();
  if (next === workspaceSaved.value) return;
  workspaceTouched += 1;
  void save.saveNow<{ root_dir: string }>({
    key: "tools.workspace",
    pending: "正在保存工作区根目录…",
    rollback: () => {
      // 失败回到实际保存值（连续保存前成功后失败时不是提交瞬间的值）。
      workspaceRoot.value = workspaceSaved.value;
    },
    commit: () => api.updateComputerSettings({ root_dir: next }),
    trackSaved: (server) => {
      workspaceSaved.value = server.root_dir || "";
    },
    apply: (server) => {
      workspaceRoot.value = server.root_dir || "";
    },
    success: "工作区根目录已保存",
    failure: "保存工作区根目录",
  });
}

/* ---------------- 工具记录（开关 + 两个保留期限） ---------------- */
type RetentionField = "output" | "record";
type RetentionMode = "forever" | "days";
interface RetentionDraft {
  /** 用户选择：永久保留 / 保留指定天数 */
  mode: RetentionMode;
  /** 指定天数的草稿（null = 还没填；不预填默认天数） */
  days: number | null;
}
type ToolHistoryResponse = {
  record_outputs: boolean;
  output_retention_days: number;
  record_retention_days?: number;
  record_count?: number | null;
  purged?: number;
  records_purged?: number;
};

const recordOutputs = ref(true);
const recordsSaved = ref({ recordOutputs: true, outputRetentionDays: 90, recordRetentionDays: 0 });
const recordCount = ref<number | null>(null);
/** 读取完成前不允许写入（暂未加载不可变成 0 或写默认天数） */
const recordsLoaded = ref(false);
const recordsLoading = ref(false);
const savingFields = ref<Record<RetentionField, boolean>>({ output: false, record: false });
/** 用户对工具记录设置做过几次编辑：迟到的初始读取不得覆盖（F14） */
let recordsTouched = 0;

/** 两个字段各自的草稿：选「指定天数」只建立草稿，保存成功才落成服务器事实。 */
const outputDraft = reactive<RetentionDraft>({ mode: "days", days: 90 });
const recordDraft = reactive<RetentionDraft>({ mode: "forever", days: null });
const retentionDrafts: Record<RetentionField, RetentionDraft> = {
  output: outputDraft,
  record: recordDraft,
};

function retentionKey(field: RetentionField): string {
  return field === "output" ? "tools.records.output-retention" : "tools.records.record-retention";
}
function retentionFieldLabel(field: RetentionField): string {
  return field === "output" ? "输出保留" : "记录保留";
}
function retentionSavedDays(field: RetentionField): number {
  return field === "output" ? recordsSaved.value.outputRetentionDays : recordsSaved.value.recordRetentionDays;
}
function retentionSavedText(field: RetentionField): string {
  const days = retentionSavedDays(field);
  return days === 0 ? "永久保留" : `保留 ${days} 天`;
}

/** 无效草稿的就地校验口径：与控件范围一致，不把未接受的值写成「将应用：0 天」。 */
const retentionInvalidHint = `请输入 1–${MAX_RETENTION_DAYS} 的整数天数，或选择永久保留`;

/** 用服务端实际保存值重置这个字段的草稿（读取完成 / 保存成功 / 失败回滚都用它）。 */
function resetRetentionDraft(field: RetentionField): void {
  const days = retentionSavedDays(field);
  const draft = retentionDrafts[field];
  if (days > 0) {
    draft.mode = "days";
    draft.days = days;
  } else {
    draft.mode = "forever";
    draft.days = null;
  }
}

/** 草稿对应的写入值：0 = 永久；null = 还没有有效天数（不可提交）。 */
function retentionDaysValue(field: RetentionField): number | null {
  const draft = retentionDrafts[field];
  if (draft.mode === "forever") return 0;
  const days = draft.days;
  if (days === null || !Number.isInteger(days) || days < 1 || days > MAX_RETENTION_DAYS) return null;
  return days;
}

function retentionDirty(field: RetentionField): boolean {
  const value = retentionDaysValue(field);
  if (value === null) return true;
  return value !== retentionSavedDays(field);
}

/** 有效且与已保存值不同：只有这时才显示「未保存 · 当前已保存 X → 将应用 Y」。 */
function retentionPending(field: RetentionField): boolean {
  return recordsLoaded.value && retentionDaysValue(field) !== null && retentionDirty(field);
}

/** 草稿不是可提交值（非整数 / 超上限 / 尚无天数）：就地校验，不显示「将应用」。 */
function retentionInvalid(field: RetentionField): boolean {
  return recordsLoaded.value && retentionDaysValue(field) === null;
}

function canSubmitRetention(field: RetentionField): boolean {
  return (
    recordsLoaded.value &&
    !savingFields.value[field] &&
    retentionDaysValue(field) !== null &&
    retentionDirty(field)
  );
}

function retentionFutureText(field: RetentionField): string {
  const value = retentionDaysValue(field);
  if (value === null) return `请填写 1–${MAX_RETENTION_DAYS} 天`;
  return value === 0 ? "永久保留" : `保留 ${value} 天`;
}

function retentionConsequence(field: RetentionField): string {
  return field === "output"
    ? "到期只清空输出全文，参数、状态、失败原因与耗时继续保留。"
    : "到期删除整条工具记录（参数、状态与输出一起删除）。";
}

function chooseRetentionMode(field: RetentionField, mode: RetentionMode): void {
  if (!recordsLoaded.value || savingFields.value[field]) return;
  const draft = retentionDrafts[field];
  if (draft.mode === mode) return;
  draft.mode = mode;
  recordsTouched += 1;
}

function onRetentionDaysInput(field: RetentionField, value: number | null): void {
  // QNumber 的必填语义保证：空 / 非法 / 低于下限都不会走到这里（也就不会变成 0）。
  retentionDrafts[field].days = value;
  recordsTouched += 1;
}

function applyRecords(server: ToolHistoryResponse): void {
  const next = {
    recordOutputs: server.record_outputs,
    outputRetentionDays: server.output_retention_days,
    recordRetentionDays: server.record_retention_days ?? recordsSaved.value.recordRetentionDays,
  };
  recordOutputs.value = next.recordOutputs;
  recordsSaved.value = next;
  resetRetentionDraft("output");
  resetRetentionDraft("record");
}

async function loadToolHistory(): Promise<void> {
  const touchedAtStart = recordsTouched;
  recordsLoading.value = true;
  try {
    const server = (await api.getToolHistorySettings()) as ToolHistoryResponse;
    if (recordsTouched !== touchedAtStart) return;
    recordCount.value = typeof server.record_count === "number" ? server.record_count : null;
    applyRecords({ ...server, record_retention_days: server.record_retention_days ?? 0 });
    recordsLoaded.value = true;
  } catch (e) {
    save.setNotice("err", `加载工具调用历史设置失败：${(e as Error).message}`, undefined, {
      retry: () => void loadToolHistory(),
    });
  } finally {
    recordsLoading.value = false;
  }
}

const recordsSaving = computed(() => savingFields.value.output || savingFields.value.record);

function toggleRecordOutputs(): void {
  if (!recordsLoaded.value || recordsSaving.value) return;
  const next = !recordOutputs.value;
  recordOutputs.value = next;
  recordsTouched += 1;
  void save.saveNow<{ record_outputs: boolean; output_retention_days: number; record_retention_days?: number; purged?: number }>({
    pending: "正在保存工具记录设置…",
    rollback: () => {
      // 回滚到真实已保存值（不是刚才的乐观值 / 提交瞬间的值）
      recordOutputs.value = recordsSaved.value.recordOutputs;
    },
    key: "tools.records.outputs",
    commit: () => api.updateToolHistorySettings({ record_outputs: next }),
    trackSaved: (server) => {
      recordsSaved.value = { ...recordsSaved.value, recordOutputs: server.record_outputs };
    },
    // F08：这次保存只拥有「保存输出全文」；响应附带的其它保留期字段可能更旧。
    apply: (server) => {
      recordOutputs.value = server.record_outputs;
    },
    success: "工具记录设置已保存",
    failure: "保存工具记录设置",
  });
}

/** 两个字段各自只记录自己的真实保存值（同字段的迟到成功不得回退更新值）。 */
function trackRetentionSaved(field: RetentionField, server: ToolHistoryResponse): void {
  if (field === "output") {
    if (typeof server.output_retention_days === "number") {
      recordsSaved.value = { ...recordsSaved.value, outputRetentionDays: server.output_retention_days };
    }
    return;
  }
  if (typeof server.record_retention_days === "number") {
    recordsSaved.value = { ...recordsSaved.value, recordRetentionDays: server.record_retention_days };
  }
}

function applyRetentionServer(field: RetentionField, server: ToolHistoryResponse): void {
  trackRetentionSaved(field, server);
  resetRetentionDraft(field);
}

function retentionSuccessMessage(field: RetentionField, server: ToolHistoryResponse): string {
  const days =
    field === "output"
      ? (server.output_retention_days ?? retentionSavedDays("output"))
      : (server.record_retention_days ?? retentionSavedDays("record"));
  const applied = days === 0 ? "永久保留" : `${days} 天`;
  const base = field === "output" ? "输出保留期已保存" : "记录保留期已保存";
  const purged = field === "output" ? server.purged : server.records_purged;
  if (typeof purged === "number" && purged > 0) {
    return field === "output"
      ? `${base}：${applied}；按新期限清理了 ${purged} 条旧输出（参数与失败原因仍在）`
      : `${base}：${applied}；按新期限删除了 ${purged} 条整条记录`;
  }
  return `${base}：${applied}`;
}

function saveRetention(field: RetentionField, days: number): void {
  const isOutput = field === "output";
  savingFields.value[field] = true;
  void save
    .saveNow<ToolHistoryResponse>({
      key: retentionKey(field),
      pending: isOutput ? "正在保存输出保留期…" : "正在保存记录保留期…",
      rollback: () => {
        // 失败回原值：草稿回到服务器实际保存的期限，不把想写但没写成的天数留在界面上。
        resetRetentionDraft(field);
      },
      commit: () =>
        (isOutput
          ? api.updateToolHistorySettings({ output_retention_days: days })
          : api.updateToolHistorySettings({ record_retention_days: days })) as Promise<ToolHistoryResponse>,
      trackSaved: (server) => trackRetentionSaved(field, server),
      apply: (server) => applyRetentionServer(field, server),
      success: (server) => retentionSuccessMessage(field, server),
      // 失败文案保持既有前缀（分区内联错误 + 可重试）
      failure: isOutput ? "保存输出保留期" : "保存记录保留期",
    })
    .finally(() => {
      savingFields.value[field] = false;
    });
}

/* ---------------- 保留期限确认（可能即时清理历史数据） ---------------- */
interface PendingRetention {
  field: RetentionField;
  days: number;
  /** 打开确认时的已保存期限基线：确认期间基线变了就不能按旧结论写。 */
  baseline: number;
}
const pendingRetention = ref<PendingRetention | null>(null);
const retentionConfirmOpen = computed(() => pendingRetention.value !== null);

const retentionConfirmTitle = computed(() => {
  const pending = pendingRetention.value;
  if (!pending) return "";
  const next = pending.days === 0 ? "永久保留" : `${pending.days} 天`;
  return `把「${retentionFieldLabel(pending.field)}」改为${next}？`;
});

const retentionConfirmDetail = computed(() => {
  const pending = pendingRetention.value;
  if (!pending) return "";
  const next = pending.days === 0 ? "永久保留" : `保留 ${pending.days} 天`;
  const effect =
    pending.days === 0
      ? pending.field === "output"
        ? "保存后停止按天清理输出全文；已有记录与输出都保留。"
        : "保存后停止按天删除整条记录；已有记录与输出都保留。"
      : pending.field === "output"
        ? "保存后立即按新期限清理已超期的输出：只清空输出全文，参数、状态、失败原因与耗时继续保留（记录本身不删）。"
        : "保存后立即按新期限删除已超期的整条工具记录（参数、状态与输出全文一起删除，不可恢复）。";
  return (
    `当前已保存：${retentionSavedText(pending.field)}；新期限：${next}。` +
    effect +
    "只有点「保存并应用」才会写入服务器；取消不会改变任何设置。"
  );
});

const retentionConfirmTone = computed<"normal" | "danger">(() => {
  const pending = pendingRetention.value;
  // 删除整条记录会丢历史数据：用危险档；只清输出正文仍是常规档。
  return pending && pending.field === "record" && pending.days > 0 ? "danger" : "normal";
});

/**
 * 待确认期间权威读取返回了别的已保存期限：取消这次确认，不按旧结论写入。
 * （重新读取完成、或字段的已保存值变化，都要求用户重新核对。）
 */
watch(
  () =>
    [
      recordsLoaded.value,
      recordsSaved.value.outputRetentionDays,
      recordsSaved.value.recordRetentionDays,
    ] as const,
  () => {
    const pending = pendingRetention.value;
    if (!pending) return;
    if (!recordsLoaded.value || pending.baseline !== retentionSavedDays(pending.field)) {
      pendingRetention.value = null;
      save.setNotice(
        "info",
        "保留期限在确认期间发生了变化，这次没有提交；请重新核对后再保存。",
        retentionKey(pending.field),
      );
    }
  },
);

function startRetentionSave(field: RetentionField): void {
  if (!canSubmitRetention(field)) return;
  const days = retentionDaysValue(field);
  if (days === null) return;
  pendingRetention.value = { field, days, baseline: retentionSavedDays(field) };
}

function cancelRetentionSave(): void {
  pendingRetention.value = null;
}

function confirmRetentionSave(): void {
  const pending = pendingRetention.value;
  pendingRetention.value = null;
  if (!pending) return;
  // 待确认期间基线 / 读取状态变了：不按旧结论写入。
  if (!recordsLoaded.value || savingFields.value[pending.field]) return;
  if (pending.baseline !== retentionSavedDays(pending.field)) {
    save.setNotice(
      "info",
      "保留期限在确认期间发生了变化，这次没有提交；请重新核对后再保存。",
      retentionKey(pending.field),
    );
    return;
  }
  if (pending.days === retentionSavedDays(pending.field)) {
    save.setNotice("info", "保留期限没有变化，这次没有提交。", retentionKey(pending.field));
    return;
  }
  saveRetention(pending.field, pending.days);
}

/* ---------------- 当前生效参数（按需诊断，只显示已保存且真实生效的值） ---------------- */
const permissionLabel = computed(() =>
  security.loaded ? security.currentLabel : security.loading ? "读取中…" : "尚未读取",
);

function fact(value: string | number | null | undefined, fallback = "读取中…"): string {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

/** 连接展示名：优先 Key 名称，其次服务商名，最后才回退到 id（不把 id 伪装成名称） */
function modelConnectionLabel(info: {
  connectionName?: string | null;
  providerName?: string | null;
  credentialId?: string | null;
}): string {
  return info.connectionName || info.providerName || info.credentialId || "";
}

/** 嵌入不是「未配置的用途」，而是「用当前内置配置」：显示名与状态都与普通用途不同（文案 1）。 */
function isEmbeddingUsage(usage: (typeof modelFacts.usages)[number]): boolean {
  return usage.usageKey === "embedding";
}
function usageDisplayLabel(usage: (typeof modelFacts.usages)[number]): string {
  return isEmbeddingUsage(usage) ? "嵌入模型" : usage.label;
}

function usageTarget(usage: (typeof modelFacts.usages)[number]): {
  credentialId: string | null;
  modelId: string | null;
} {
  return usage.followsDefault && usage.resolved
    ? { credentialId: usage.resolved.credentialId, modelId: usage.resolved.modelId }
    : { credentialId: usage.credentialId ?? null, modelId: usage.modelId ?? null };
}

function usageFactLine(usage: (typeof modelFacts.usages)[number]): string {
  // 嵌入模型用的是 QIO 当前内置配置，不写成「沿用现有处理方式 / 未接通」这类会让人误判的措辞。
  // 限制说明只在「模型与服务 → 用途分配」里集中写一次，这里只给结论。
  if (isEmbeddingUsage(usage)) return "使用当前配置";
  const target = usageTarget(usage);
  // 没有真实目标时把后端的原话写出来：视频 / 语音 / 嵌入是「沿用现有处理方式」、
  // 研究是「未接通」。写成「尚未解析」会让人以为只是还没加载完。
  if (!target.modelId) return usage.note || "尚未解析";
  const connection = modelConnectionLabel({
    connectionName: usage.connectionName,
    providerName: usage.providerName,
    credentialId: target.credentialId,
  });
  return connection ? `${target.modelId} · ${connection}` : target.modelId;
}

const diagnosticsEl = ref<HTMLDetailsElement | null>(null);

/** 搜索定位「当前生效参数」时展开诊断区（定位由 SettingsView 负责，这里只保证目标可展开可见）。 */
function expandDiagnosticsForReveal(): void {
  const target = settingsReveal.target;
  if (!target || !diagnosticsEl.value) return;
  if (target.key === "tools.effective" || target.key.startsWith("tools.effective.")) {
    diagnosticsEl.value.open = true;
  }
}

watch(() => settingsReveal.target?.token, expandDiagnosticsForReveal);

/* 复制脱敏事实：只用本页已经展示的数据，不重新读一遍参数、不包含任何密钥。 */
const copyState = ref<"idle" | "ok" | "fail">("idle");
let copyTimer: ReturnType<typeof setTimeout> | null = null;
const copyButtonText = computed(() => {
  if (copyState.value === "ok") return "已复制";
  if (copyState.value === "fail") return "复制失败（可手动选择下方文字）";
  return "复制脱敏参数";
});

function copyFact(value: number | null, fallback = "尚未读取"): string {
  return value === null || value === undefined ? fallback : String(value);
}

function copyConnectionLabel(info: {
  connectionName?: string | null;
  providerName?: string | null;
  credentialId?: string | null;
}): string {
  const label = modelConnectionLabel(info);
  if (!label) return "";
  // 脱敏：没有展示名时不要把 Key 的连接 id 复制出去。
  const id = info.credentialId ?? "";
  return id && label === id ? "已配置连接（编号已脱敏）" : label;
}

function copyUsageLine(usage: (typeof modelFacts.usages)[number]): string {
  const label = usageDisplayLabel(usage);
  if (isEmbeddingUsage(usage)) return `${label}：使用当前配置`;
  const target = usageTarget(usage);
  if (!target.modelId) return `${label}：${usage.note || "尚未解析"}`;
  const connection = copyConnectionLabel({
    connectionName: usage.connectionName,
    providerName: usage.providerName,
    credentialId: target.credentialId,
  });
  return `${label}：${target.modelId}${connection ? " · " + connection : ""}`;
}

function copyDefaultModelLine(): string {
  const model = modelFacts.defaultModel;
  if (!model) return modelFacts.loaded ? "尚未设置" : "尚未读取";
  const connection = copyConnectionLabel(model);
  return `${model.modelId}${connection ? " · " + connection : ""}`;
}

function diagnosticsPlainText(): string {
  const lines = [
    "QIO 当前生效参数（只读诊断；脱敏，不含密钥）",
    `权限模式：${permissionLabel.value}`,
    `工作区根目录：${workspaceSaved.value || "（默认工作区）"}`,
    `记忆分段：${copyFact(effectiveFacts.memoryTurns)} 轮 · 单段 ${copyFact(effectiveFacts.memoryTokens)}`,
    `迭代上限：${copyFact(effectiveFacts.maxIterations)}`,
    `输出预算：${copyFact(effectiveFacts.outputTokenBudget)}`,
    `搜索条数：${copyFact(effectiveFacts.searchTopK)}`,
    `正文字符预算：${copyFact(effectiveFacts.searchMaxFetchChars)}`,
    `免密钥搜索：${
      effectiveFacts.searchKeyless === null ? "尚未读取" : effectiveFacts.searchKeyless ? "开启" : "关闭"
    }`,
    `SearXNG：${effectiveFacts.searxngUrl || "（未配置）"}`,
    `后台整理：${
      effectiveFacts.maintenanceEnabled === null
        ? "尚未读取"
        : effectiveFacts.maintenanceEnabled
          ? `开启 · 每 ${copyFact(effectiveFacts.maintenanceInterval)} 小时`
          : "关闭"
    }`,
    `工具记录：${recordsSaved.value.recordOutputs ? "保存输出全文" : "不保存输出全文"} · 输出保留 ${retentionSavedText("output")} · 记录保留 ${retentionSavedText("record")}`,
    `默认模型：${copyDefaultModelLine()}`,
  ];
  for (const usage of modelFacts.usages) lines.push(`用途 · ${copyUsageLine(usage)}`);
  return lines.join("\n");
}

async function copyDiagnostics(): Promise<void> {
  try {
    const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;
    if (!clipboard || typeof clipboard.writeText !== "function") {
      throw new Error("这个环境没有可用的剪贴板");
    }
    await clipboard.writeText(diagnosticsPlainText());
    copyState.value = "ok";
  } catch {
    // 如实说失败：环境不支持 / 写入被拒绝都不显示「已复制」。
    copyState.value = "fail";
  }
  if (copyTimer) clearTimeout(copyTimer);
  copyTimer = setTimeout(() => {
    copyState.value = "idle";
    copyTimer = null;
  }, 2500);
}

function reloadRecords(): void {
  if (!recordsLoading.value) void loadToolHistory();
}

onMounted(() => {
  void loadComputerSettings();
  void loadToolHistory();
  expandDiagnosticsForReveal();
});

onBeforeUnmount(() => {
  if (copyTimer) {
    clearTimeout(copyTimer);
    copyTimer = null;
  }
});
</script>

<template>
  <section class="set-section" data-settings-section="tools" aria-label="工具与权限设置">
    <!--
      这里**不再**写自己的「权限」标题与说明：PermissionModeSettings 自带标题与三档说明，
      写在外面会让同一句说明在页面上出现两次。规则本身仍由该组件维护。
    -->
    <div data-settings-key="tools.permission">
      <PermissionModeSettings />
    </div>

    <header class="set-section__head">
      <h2>电脑操控</h2>
    </header>

    <SettingRow
      title="工作区根目录"
      desc="QIO 默认可访问的目录；之外默认要审批"
      settings-key="tools.workspace"
    >
      <QInput
        :model-value="workspaceRoot"
        class="set-input mono"
        placeholder="留空则用默认工作区"
        mono
        aria-label="工作区根目录"
        @update:model-value="onWorkspaceInput"
        @change="saveWorkspace"
      />
    </SettingRow>

    <header class="set-section__head">
      <h2>工具记录</h2>
    </header>

    <p v-if="!recordsLoaded || recordsLoading" class="set-hint" data-im="tools-records-status">
      <template v-if="recordsLoading">正在读取工具记录设置…</template>
      <template v-else>工具记录设置尚未读取；读取完成前不会保存任何更改。</template>
      <button
        v-if="!recordsLoading"
        type="button"
        class="ret-link"
        data-im="tools-records-reload"
        @click="reloadRecords"
      >重新读取</button>
    </p>

    <p class="set-hint">
      输出到期只清空输出全文；整条记录到期会删除记录本身（含输出）。两项都可以设为永久保留。
    </p>

    <SettingRow
      title="保存输出全文"
      desc="关闭后仍保留基本记录（参数、状态、失败原因与耗时），只是没有输出全文；不改动此前保留期限"
      settings-key="tools.records.record-outputs"
    >
      <button
        type="button"
        class="qio-switch"
        :class="{ on: recordOutputs }"
        role="switch"
        :aria-checked="recordOutputs"
        aria-label="保存工具输出全文开关"
        :disabled="!recordsLoaded || recordsSaving"
        @click="toggleRecordOutputs"
      ></button>
      <span class="set-state mono" aria-hidden="true">{{ recordOutputs ? "开启" : "关闭" }}</span>
    </SettingRow>

    <SettingRow
      class="ret-row"
      title="输出保留天数"
      desc="到期只清空输出全文，参数与失败原因继续保留（与删除整条记录不同）"
      settings-key="tools.records.output-retention"
    >
      <div
        class="set-stack ret-field"
        data-retention-field="output"
        :data-retention-dirty="retentionDirty('output') ? '1' : '0'"
      >
        <div class="ret-modes" role="radiogroup" aria-label="输出保留方式">
          <button
            type="button"
            class="ret-mode"
            role="radio"
            :aria-checked="outputDraft.mode === 'forever'"
            :data-retention-mode="outputDraft.mode === 'forever' ? 'forever' : 'days'"
            :disabled="!recordsLoaded || savingFields.output"
            @click="chooseRetentionMode('output', 'forever')"
          >永久保留</button>
          <button
            type="button"
            class="ret-mode"
            role="radio"
            :aria-checked="outputDraft.mode === 'days'"
            :disabled="!recordsLoaded || savingFields.output"
            @click="chooseRetentionMode('output', 'days')"
          >保留指定天数</button>
        </div>
        <div v-if="outputDraft.mode === 'days'" class="ret-days">
          <QNumber
            class="set-num"
            :model-value="outputDraft.days"
            :min="1"
            :max="MAX_RETENTION_DAYS"
            required
            mono
            label="输出保留（天）"
            unit="天"
            :disabled="!recordsLoaded || savingFields.output"
            :invalid-hint="retentionInvalidHint"
            @update:model-value="onRetentionDaysInput('output', $event)"
          />
        </div>
        <button
          type="button"
          class="qio-btn mini"
          data-settings-action="save-retention"
          :disabled="!canSubmitRetention('output')"
          @click="startRetentionSave('output')"
        >保存</button>
        <!-- 无改动 / 尚未读取时不显示「将应用」：同值不再写两遍 -->
        <p
          v-if="recordsLoaded && retentionInvalid('output')"
          class="ret-fact ret-fact--warning"
          data-retention-invalid
          role="alert"
        >{{ retentionInvalidHint }}</p>
        <p v-if="recordsLoaded && !retentionPending('output')" class="ret-fact" data-retention-saved>
          当前已保存：<span class="mono">{{ retentionSavedText('output') }}</span>
        </p>
        <p
          v-if="retentionPending('output')"
          class="ret-fact ret-fact--warning"
          data-retention-next
          data-retention-dirty="1"
        >
          未保存 · 当前已保存 <span class="mono">{{ retentionSavedText('output') }}</span>
          → 将应用 <span class="mono">{{ retentionFutureText('output') }}</span>
          · {{ retentionConsequence('output') }}
        </p>
      </div>
    </SettingRow>

    <SettingRow
      class="ret-row"
      title="记录保留天数"
      desc="到期删除整条工具记录（参数、状态与输出一起）；默认永久保留"
      settings-key="tools.records.record-retention"
    >
      <div
        class="set-stack ret-field"
        data-retention-field="record"
        :data-retention-dirty="retentionDirty('record') ? '1' : '0'"
      >
        <div class="ret-modes" role="radiogroup" aria-label="记录保留方式">
          <button
            type="button"
            class="ret-mode"
            role="radio"
            :aria-checked="recordDraft.mode === 'forever'"
            :data-retention-mode="recordDraft.mode === 'forever' ? 'forever' : 'days'"
            :disabled="!recordsLoaded || savingFields.record"
            @click="chooseRetentionMode('record', 'forever')"
          >永久保留</button>
          <button
            type="button"
            class="ret-mode"
            role="radio"
            :aria-checked="recordDraft.mode === 'days'"
            :disabled="!recordsLoaded || savingFields.record"
            @click="chooseRetentionMode('record', 'days')"
          >保留指定天数</button>
        </div>
        <div v-if="recordDraft.mode === 'days'" class="ret-days">
          <QNumber
            class="set-num"
            :model-value="recordDraft.days"
            :min="1"
            :max="MAX_RETENTION_DAYS"
            required
            mono
            label="记录保留（天）"
            unit="天"
            :disabled="!recordsLoaded || savingFields.record"
            :invalid-hint="retentionInvalidHint"
            @update:model-value="onRetentionDaysInput('record', $event)"
          />
        </div>
        <button
          type="button"
          class="qio-btn mini"
          data-settings-action="save-retention"
          :disabled="!canSubmitRetention('record')"
          @click="startRetentionSave('record')"
        >保存</button>
        <!-- 无改动 / 尚未读取时不显示「将应用」：同值不再写两遍 -->
        <p
          v-if="recordsLoaded && retentionInvalid('record')"
          class="ret-fact ret-fact--warning"
          data-retention-invalid
          role="alert"
        >{{ retentionInvalidHint }}</p>
        <p v-if="recordsLoaded && !retentionPending('record')" class="ret-fact" data-retention-saved>
          当前已保存：<span class="mono">{{ retentionSavedText('record') }}</span>
          <template v-if="recordCount !== null"> · 当前共 {{ recordCount }} 条记录</template>
        </p>
        <p
          v-if="retentionPending('record')"
          class="ret-fact ret-fact--warning"
          data-retention-next
          data-retention-dirty="1"
        >
          未保存 · 当前已保存 <span class="mono">{{ retentionSavedText('record') }}</span>
          → 将应用 <span class="mono">{{ retentionFutureText('record') }}</span>
          · {{ retentionConsequence('record') }}
        </p>
      </div>
    </SettingRow>

    <!-- 当前生效参数：默认收起，按需展开；只用已保存且真实生效的事实，不额外读一遍完整参数。 -->
    <details
      ref="diagnosticsEl"
      class="set-diag"
      data-settings-key="tools.effective"
      data-im="tools-diagnostics"
    >
      <summary class="set-diag__summary">
        当前生效参数（只读诊断）
        <span class="set-diag__hint">已保存且真实生效的值；排查时按需展开</span>
      </summary>
      <div class="set-diag__body">
        <div class="set-diag__bar">
          <button
            type="button"
            class="qio-btn mini quiet"
            data-settings-action="copy-diagnostics"
            @click="copyDiagnostics"
          >{{ copyButtonText }}</button>
          <!-- 核对入口：确认/保存期间服务端事实可能变化，重新读取后再决定（不自动写） -->
          <button
            type="button"
            class="qio-btn mini quiet"
            data-im="tools-records-reload"
            :disabled="recordsLoading"
            @click="reloadRecords"
          >重新读取工具记录</button>
          <span class="set-diag__note" :data-copy-state="copyState" role="status">
            <template v-if="copyState === 'fail'">剪贴板不可用：请手动选择下方文字复制。</template>
            <template v-else>复制内容只包含本页已展示的事实，不含密钥。</template>
          </span>
        </div>

        <dl class="set-raw">
          <dt>权限模式</dt>
          <dd>{{ permissionLabel }}</dd>
          <dt>工作区根目录</dt>
          <dd>{{ workspaceSaved || "（默认工作区）" }}</dd>
          <dt>记忆分段</dt>
          <dd>
            {{ fact(effectiveFacts.memoryTurns) }}
            <template v-if="effectiveFacts.memoryTurns !== null">轮 · 单段 {{ fact(effectiveFacts.memoryTokens) }}</template>
          </dd>
          <dt>迭代上限</dt>
          <dd>{{ fact(effectiveFacts.maxIterations) }}</dd>
          <dt>输出预算</dt>
          <dd>{{ fact(effectiveFacts.outputTokenBudget) }}</dd>
          <dt>搜索条数</dt>
          <dd>{{ fact(effectiveFacts.searchTopK) }}</dd>
          <dt>正文字符预算</dt>
          <dd>{{ fact(effectiveFacts.searchMaxFetchChars) }}</dd>
          <dt>免密钥搜索</dt>
          <dd>
            <template v-if="effectiveFacts.searchKeyless === null">读取中…</template>
            <template v-else>
              {{ effectiveFacts.searchKeyless ? "开启（Exa / Parallel / DuckDuckGo）" : "关闭" }}
            </template>
          </dd>
          <dt>SearXNG</dt>
          <dd>{{ fact(effectiveFacts.searxngUrl, "（未配置）") }}</dd>
          <dt>后台整理</dt>
          <dd>
            <template v-if="effectiveFacts.maintenanceEnabled === null">读取中…</template>
            <template v-else>
              {{
                effectiveFacts.maintenanceEnabled
                  ? `开启 · 每 ${fact(effectiveFacts.maintenanceInterval)} 小时`
                  : "关闭"
              }}
            </template>
          </dd>
          <dt>工具记录</dt>
          <dd>
            {{ recordsSaved.recordOutputs ? "保存输出全文" : "不保存输出全文" }} ·
            输出保留 {{ recordsSaved.outputRetentionDays === 0 ? "永久" : recordsSaved.outputRetentionDays + " 天" }} ·
            记录保留 {{ recordsSaved.recordRetentionDays === 0 ? "永久" : recordsSaved.recordRetentionDays + " 天" }}
          </dd>
          <dt data-settings-key="tools.effective.model-default">默认模型</dt>
          <dd data-settings-key="tools.effective.model-default">
            <template v-if="modelFacts.defaultModel">
              {{ modelFacts.defaultModel.modelId }}
              <template v-if="modelConnectionLabel(modelFacts.defaultModel)">
                · {{ modelConnectionLabel(modelFacts.defaultModel) }}
              </template>
            </template>
            <template v-else-if="modelFacts.loaded">尚未设置</template>
            <template v-else>由「模型与服务」提供，尚未读取</template>
          </dd>
        </dl>

        <p
          v-if="modelFacts.usages.length"
          class="set-hint"
          data-settings-key="tools.effective.usages-note"
        >
          共同条件：未单独分配的用途跟随默认模型。下面每行显示它当前实际使用的模型，
          或该用途当前的处理方式。
        </p>

        <dl v-if="modelFacts.usages.length" class="set-raw" data-settings-key="tools.effective.usages">
          <template v-for="usage in modelFacts.usages" :key="usage.usageKey">
            <dt>{{ usageDisplayLabel(usage) }}</dt>
            <!-- 只显示一次结论：usageFactLine 已经给出「实际模型 / 沿用现有处理方式 / 未接通」，
                 不再在行尾补一句同样的括注（文案 9：同一句不在同一行说两遍）。 -->
            <dd>
              <span :data-usage-status="usage.status">{{ usageFactLine(usage) }}</span>
            </dd>
          </template>
        </dl>
      </div>
    </details>

    <div v-if="notice" :data-settings-notice="'tools'">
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

    <!-- 保留期限确认：修改可能即时清理历史数据，先把将应用的期限与后果说清。 -->
    <QConfirm
      :open="retentionConfirmOpen"
      :title="retentionConfirmTitle"
      :detail="retentionConfirmDetail"
      confirm-text="保存并应用"
      cancel-text="取消"
      :tone="retentionConfirmTone"
      variant="layer"
      title-id="qio-retention-confirm-title"
      @confirm="confirmRetentionSave"
      @cancel="cancelRetentionSave"
    />
  </section>
</template>

<style scoped>
/* 保留期限：方式选择 + 天数 + 显式保存；都是透明行/纯文字控件，不新增卡片或底色 */
/* 保留期限控件比一行高：标题顶端对齐，不跟着控件垂直居中 */
.ret-row { align-items: start; }
.ret-field { gap: 6px; }
.ret-modes {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 14px;
  align-items: center;
}
.ret-mode {
  font: inherit;
  font-family: var(--sans);
  font-size: 12.5px;
  color: var(--text-secondary);
  background: none;
  border: 0;
  border-radius: 0;
  padding: 4px 2px;
  cursor: pointer;
  position: relative;
}
.ret-mode[aria-checked="true"] {
  color: var(--link);
  font-weight: 600;
}
.ret-mode[aria-checked="true"]::before {
  content: "";
  position: absolute;
  left: -8px;
  top: 50%;
  width: 4px;
  height: 4px;
  margin-top: -2px;
  border-radius: 50%;
  background: var(--accent);
}
.ret-mode:hover:not(:disabled) { color: var(--text-strong); }
.ret-mode:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.ret-mode:disabled { opacity: 0.55; cursor: default; }
.ret-days { display: flex; align-items: center; }
.ret-fact {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.ret-fact[data-retention-dirty="1"],
.ret-fact--warning { color: var(--warning); }
.ret-link {
  font: inherit;
  font-size: 11px;
  color: var(--link);
  background: transparent;
  border: 0;
  border-radius: 0;
  padding: 0 0 0 8px;
  height: auto;
  cursor: pointer;
}
.ret-link:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }

/* 当前生效参数：按需诊断区（默认收起） */
.set-diag {
  margin: 16px 0 4px;
  border-top: 1px solid var(--border-subtle);
  padding-top: 3px;
}
.set-diag__summary {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 0;
  font-size: 12.5px;
  color: var(--text-secondary);
  cursor: pointer;
}
.set-diag__summary:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.set-diag__hint { font-size: 11px; color: var(--text-muted); }
.set-diag__body { padding: 2px 0 6px; min-width: 0; }
.set-diag__bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.set-diag__note { font-size: 11px; color: var(--text-muted); }
.set-diag__note[data-copy-state="fail"] { color: var(--warning); }
</style>
