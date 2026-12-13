<script setup lang="ts">
import { vQioTip } from "../composables/useQioTip";
/**
 * 一轮的**唯一**过程区域（契约 §1.5）。
 *
 * 默认可见区（运行中也不例外）= 状态行 + 当前阶段名 + 最新一条说明 + 一行工具摘要：
 * * 运行中**不再自动展开**历史（问题 4：旧阶段 / 旧说明 / 逐项工具卡都不该默认可见）；
 * * 历史抽屉与「当前阶段明细（逐项调用）」是**两个独立状态**，各自记自己的展开键；
 * * 完成 / 失败 / 停止自动收起，但用户手动开过、或正在上翻阅读时不动；
 * * 失败 / 停止显示后端给的一句话原因 + **确实可用**的操作（问题 7），详情默认折叠。
 *
 * 内联审批与弹窗共用 `ApprovalFacts.vue`（问题 1）：内联卡说完整的
 * 「做什么 / 为什么 / 真实操作 / 范围 / 风险 / 验证 / 预算」，并提供
 * 「查看完整信息」打开原弹窗；任一时刻同一 approval_id 只有一套有效按钮。
 *
 * 展开状态存在 store（stores/turnProcess.ts）：虚拟列表会卸载条目，组件内的 ref
 * 会在滚出视野时丢掉；键里带 topic / turn_id / stage_id，跨刷新也能恢复。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";
import MessageItem from "./MessageItem.vue";
import NarrativeStage from "./NarrativeStage.vue";
import TurnTimingPanel from "./TurnTimingPanel.vue";
import ApprovalFacts from "./ApprovalFacts.vue";
import {
  approvalFacts,
  useApprovalsStore,
  type ApprovalBudget,
} from "../stores/approvals";
import type { CatalogResponse } from "../services/modelCatalog";
import {
  currentStageOf,
  groupTurnItems,
  normalizeTurnActionsForStatus,
  useSessionStore,
  type StreamMessage,
  type TurnAction,
  type TurnFacts,
  type TurnStage,
} from "../stores/session";
import {
  fileReadFailureName,
  isFileReadFailureTool,
} from "./toolFailureFacts";
// 行内恢复动作复用全局问题的处理入口（同一套设置深链，不各写一份）
import { runGlobalIssueAction } from "./feedback/issueActions";
import {
  isProcessExpanded,
  isProcessManual,
  isStageDetailManual,
  isStageDetailOpen,
  processKey,
  setProcessExpanded,
  setStageDetailOpen,
  toggleProcess,
  toggleStageDetail as toggleStageDetailState,
} from "../stores/turnProcess";

const props = defineProps<{
  /** 这一轮的 turn_id（空串 = 旧历史记录，没有 turn 归属） */
  turnId: string;
  /** 过程条目（中间话 + 工具卡 + legacy 叙事行），按到达顺序 */
  items: StreamMessage[];
  /** 阶段（契约 §1.3；空数组 = legacy 平铺，不伪造阶段） */
  stages: TurnStage[];
  /** TURN_END 的权威事实（没有 = 还在跑 / 旧记录） */
  facts: TurnFacts | null;
  /** 这一轮正在运行 */
  running: boolean;
  /** 这一轮已受理但还没开始 */
  queued?: boolean;
}>();

const session = useSessionStore();
const approvals = useApprovalsStore();

// -- 展开状态：历史抽屉 / 当前阶段明细 分开管理 -------------------------

/** 历史抽屉的键：话题 + 轮（整轮级区域）—— 跨轮 / 跨话题不串 */
const historyKey = computed(() =>
  processKey(session.currentTopicId, props.turnId || props.items[0]?.id || "-"),
);
const historyManual = computed(() => isProcessManual(historyKey.value));
const historyOpen = computed(() => isProcessExpanded(historyKey.value));

/** 当前阶段明细（逐项调用）的键：**带 stage_id** —— 与历史抽屉是两个独立状态 */
const stageKey = computed(() => {
  const stage = currentStageOf(props.stages);
  return props.turnId && stage
    ? processKey(session.currentTopicId, props.turnId, stage.stageId)
    : "";
});
const stageDetailOpen = computed(() => !!stageKey.value && isStageDetailOpen(stageKey.value));

function toggleHistory() {
  toggleProcess(historyKey.value, !historyOpen.value);
}

function toggleStageDetail() {
  if (!stageKey.value) return;
  toggleStageDetailState(stageKey.value, !stageDetailOpen.value);
}

/**
 * 默认展开策略（契约 §1.5）：
 * * 运行中**不自动展开**任何东西 —— 默认可见区已经够用；
 * * 完成 / 失败 / 停止 → 自动收起历史与当前阶段明细；
 * * 用户手动开合过 → 不再自动改（保留既有保护）；
 * * 用户正在上翻阅读（没在跟随底部）→ 不强制收起，避免把正在读的内容抽走。
 */
watch(
  () => props.running,
  (now, before) => {
    if (now === before) return;
    if (now) return;
    if (!session.streamFollowing) return;
    if (!historyManual.value) setProcessExpanded(historyKey.value, false);
    const key = stageKey.value;
    if (key && !isStageDetailManual(key)) setStageDetailOpen(key, false);
  },
  { immediate: true },
);

// -- 过程内容 ---------------------------------------------------------

const stages = computed(() => props.stages);
const currentStage = computed(() =>
  props.running || props.queued ? currentStageOf(stages.value) : null,
);
const historyStages = computed(() => {
  const current = currentStage.value;
  return current ? stages.value.filter((s) => s.stageId !== current.stageId) : stages.value;
});

const tools = computed(() => props.items.filter((m) => m.role === "tool"));
const interims = computed(() => props.items.filter((m) => m.role === "assistant"));

function toolsOf(stageId: string): StreamMessage[] {
  return tools.value.filter((m) => (m.stageId ?? "") === stageId);
}
const looseTools = computed(() => tools.value.filter((m) => !m.stageId));

/** 当前阶段的逐项调用（默认收起：逐项工具卡不进默认可见区） */
const currentStageTools = computed(() =>
  currentStage.value ? toolsOf(currentStage.value.stageId) : [],
);
const currentStageRunningTools = computed(() =>
  currentStageTools.value.filter((m) => m.toolStatus === "running" || m.toolRunning === true),
);
const currentStageDetailLabel = computed(() => {
  const all = currentStageTools.value;
  const bits = [`本阶段 ${all.length} 次调用`];
  if (currentStageRunningTools.value.length) {
    bits.push(`${currentStageRunningTools.value.length} 项运行中`);
  }
  return bits.join(" · ");
});

/**
 * 没有阶段归属的中间话（旧后端 / 旧记录）：仍然按过程说明行渲染。
 *
 * 带 stage_id 的中间话**不在这里** —— 它是该阶段的历次说明之一（StageNote），
 * 由阶段的 notes 渲染，避免出现并列的过程气泡。
 * 兜底：如果它的文字在任何阶段说明里都找不到（阶段被裁剪 / 归属失败），
 * 仍然按过程说明行渲染 —— 绝不因为归属问题把已经生成的字丢掉。
 */
const looseInterims = computed(() => {
  const noteTexts = new Set<string>();
  for (const stage of stages.value) {
    for (const note of stage.notes) noteTexts.add(note.text);
  }
  return interims.value.filter((m) => {
    if (!m.stageId) return true;
    return !noteTexts.has(m.content.trim());
  });
});

/** 这条中间话归属的阶段（找不到 = 未归属，显式 stage_id=null 的生成中文字就是这种） */
function assignedStageId(m: StreamMessage): string {
  const id = String(m.stageId ?? "").trim();
  return id && stages.value.some((s) => s.stageId === id) ? id : "";
}
/** 未归属的中间话：它是「正在生成」的说明（契约 §1.1：等带 stage_id 的快照就地归位） */
const unassignedInterims = computed(() =>
  interims.value.filter((m) => m.content.trim() && !assignedStageId(m)),
);
const looseLiveNote = computed(
  () => unassignedInterims.value[unassignedInterims.value.length - 1]?.content.trim() ?? "",
);

/**
 * 阶段名与一条说明的关系（04）。
 *
 * 后端未给阶段名时，阶段名就是本条说明（两者完全相同）；给了名字但被截断时，
 * 阶段名可能是说明的前缀。展示层只做去重，不改数据：
 * - exact：阶段名与说明文字相同 → 只显示一次；
 * - truncated：名字是长说明的截短版 → 折叠态可以只显示名字，但展开后的完整说明仍在。
 * 20 字的下限避免把「分析」这类短阶段名误判成「分析日志…」的截短版。
 */
type StageNameRelation = "none" | "exact" | "truncated";
function stageNameRelation(stage: TurnStage | null | undefined, text: string): StageNameRelation {
  const name = String(stage?.name ?? "").trim();
  const note = String(text ?? "").trim();
  if (!name || !note) return "none";
  if (name === note) return "exact";
  if (name.length >= 20 && note.length > name.length && note.startsWith(name)) return "truncated";
  return "none";
}

/** 当前阶段默认可见的最新说明：被阶段名完全覆盖时不再重复。 */
const currentStageVisibleNote = computed(() => {
  const stage = currentStage.value;
  if (!stage || !stage.notes.length) return "";
  const latest = stage.notes[stage.notes.length - 1];
  if (stageNameRelation(stage, latest.text) === "none") return latest.text;
  // 被名字覆盖：折叠态只留阶段名；完整说明（以及更早的说明）在展开后的历史里。
  return "";
});

/**
 * 当前说明（默认可见的那一句）：当前阶段的最新说明与「未归属的生成中文字」谁更新就显示谁。
 * 两者都可能出现（先实时到达、后补 stage_id），所以按到达顺序比一次，不做猜测。
 */
const currentNote = computed(() => {
  const stage = currentStage.value;
  const note = stage?.notes.length ? stage.notes[stage.notes.length - 1] : null;
  const visibleNote = currentStageVisibleNote.value;
  const loose = unassignedInterims.value[unassignedInterims.value.length - 1];
  if (!note) return loose?.content.trim() ?? "";
  if (!loose) return visibleNote;
  const noteIndex = props.items.findIndex((m) => m.id === note.narrativeId);
  const looseIndex = props.items.indexOf(loose);
  if (noteIndex === -1) return loose.content.trim();
  return looseIndex > noteIndex ? loose.content.trim() : visibleNote;
});
/**
 * 当前阶段**更早的说明**（最新一条已经在当前阶段块里突出显示）。
 *
 * 没有它时，运行中的用户只能看到本阶段的最后一句；前几句要等转阶段后才进历史。
 * 这里把它们放进可展开历史，且与当前块不重复（同一段文字只出现一次）。
 * 只去掉**完全相同**的阶段名；截短版保留全文，展开后仍能读到完整说明。
 */
const currentStageEarlierNotes = computed(() => {
  const stage = currentStage.value;
  if (!stage || !stage.notes.length) return [];
  const latest = stage.notes[stage.notes.length - 1];
  const kept = stage.notes.filter((note) => stageNameRelation(stage, note.text) !== "exact");
  // 最新一条仍然在折叠态可见时，历史抽屉只放更早的；被阶段名覆盖 /
  // 只显示了截短版时，完整说明要留在展开后的历史里。
  if (currentStageVisibleNote.value) return kept.filter((note) => note !== latest);
  return kept;
});

/** 抽屉里这一组说明的标题：可能包含当前阶段的完整说明（04）。 */
const currentStageEarlierLabel = computed(() => {
  const stage = currentStage.value;
  if (!stage || !stage.notes.length) return "更早的说明";
  return stageNameRelation(stage, stage.notes[stage.notes.length - 1].text) === "truncated"
    ? "当前阶段的完整说明"
    : "更早的说明";
});

/** 历史抽屉里的阶段说明：完全相同的第一条不再重复；截短版保留全文。 */
function notesForStage(stage: TurnStage): typeof stage.notes {
  return stage.notes.filter((note) => stageNameRelation(stage, note.text) !== "exact");
}

/** legacy（没有阶段）：运行中把最后一句中间话当作「当前说明」，但不给它编一个阶段名 */
const lastLooseLine = computed(() => {
  const last = props.items[props.items.length - 1];
  if (!last || last.role !== "assistant") return "";
  return last.content.trim();
});

// -- 系统事实 ---------------------------------------------------------

const runningTools = computed(() =>
  tools.value.filter((m) => m.toolStatus === "running" || m.toolRunning === true),
);
function toolStateOf(m: StreamMessage): string {
  return m.toolStatus ?? (m.toolOk === false ? "failed" : "success");
}
/** 失败 / 取消 / 结果未收到分开数：不把「取消」说成「失败」 */
const failedTools = computed(() => tools.value.filter((m) => toolStateOf(m) === "failed"));
const cancelledTools = computed(() => tools.value.filter((m) => toolStateOf(m) === "cancelled"));
const unknownTools = computed(() => tools.value.filter((m) => toolStateOf(m) === "unknown"));
/** 成功但尚未生效、仍在等用户确认的调用（只认后端结构化事实） */
const awaitingApprovalTools = computed(() => tools.value.filter(isAwaitingApprovalTool));

/**
 * 本轮知识提交的结局按「可追踪身份」分别保留（问题 3）：
 *
 * - 后端给了稳定身份（toolKnowledgeKey，同一内容/类别/范围的重试共用）时，
 *   同一身份以**最后一次结局**为准：失败后同一条知识重试成功，不再念旧失败；
 * - 没有身份关联的多次提交**各自保留**：A 失败、B 等待审批都要如实显示，
 *   不能因为最后一次是成功/等待审批就把 A 的失败抹掉（缺少关联时不默认是重试）。
 */
const knowledgeProposals = computed(() => tools.value.filter(isKnowledgeProposal));
function knowledgeKeyOf(m: StreamMessage): string {
  return String(m.toolKnowledgeKey ?? "").trim();
}
/** 有明确身份、且同一身份后面已出现非失败结局的失败提交（这次重试已解决它）。 */
const resolvedKnowledgeFailures = computed(() => {
  const list = knowledgeProposals.value;
  const resolved = new Set<StreamMessage>();
  list.forEach((current, index) => {
    const key = knowledgeKeyOf(current);
    if (!key || toolStateOf(current) !== "failed") return;
    const retried = list
      .slice(index + 1)
      .some((next) => knowledgeKeyOf(next) === key && toolStateOf(next) !== "failed");
    if (retried) resolved.add(current);
  });
  return resolved;
});
/** 默认摘要里真正要报的失败：已被同身份重试解决的旧失败不再念（细节仍在工具卡里）。 */
const summaryFailedTools = computed(() =>
  failedTools.value.filter(
    (m) => !(isKnowledgeProposal(m) && resolvedKnowledgeFailures.value.has(m)),
  ),
);
const runningToolLabel = computed(
  () => runningTools.value[0]?.presentation?.title || runningTools.value[0]?.toolName || "",
);

// -- 结构化终态：缺凭据导致这一轮**没有开始**（unavailable + credential_unavailable） --

/**
 * 只认后端**结构化**事实：status === "unavailable" 且 reason_code 是凭据类原因。
 *
 * #16：以前只认 `credential_unavailable`，而额度用完 / 已撤销 / 已停用等真实原因
 * 在中间层被压成了同一个码 —— 前端只能显示「还没有配置可用的模型凭据」。现在
 * 后端把真实原因带到 TURN_END：同一个「未开始」状态，按原因说不同的话。
 *
 * 旧记录没有错误码时一律保持兼容（继续按「未完成」呈现），**绝不用中文关键词猜原因**；
 * 其它终态（incomplete / failed / cancelled / 已受理 / 排队 / 等待审批）各自语义不变。
 */
const CREDENTIAL_UNAVAILABLE_CODES = new Set([
  "credential_unavailable",
  "no_credential",
  "budget_exhausted",
  "credential_revoked",
  "credential_expired",
  "credential_disabled",
  "credential_unverified",
  "secret_missing",
  "credential_missing",
]);
const noCredential = computed(
  () =>
    !!props.facts &&
    props.facts.status === "unavailable" &&
    CREDENTIAL_UNAVAILABLE_CODES.has(String(props.facts.reasonCode ?? "")),
);
/** 额度用完是「真实原因」，不是「没配 Key」：标题、解释、入口都要按它说。 */
const quotaExhausted = computed(
  () => noCredential.value && String(props.facts?.reasonCode ?? "") === "budget_exhausted",
);

/** 菜单路径属于「旧提示」：结构化状态已经给了真实动作，就不再让用户去找菜单。 */
function withoutMenuPathHints(text: string): string {
  return text
    .replace(/[（(][^（）()]*设置\s*(?:→|->|›|>)[^（）()]*[）)]/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

/** 这类状态的短原因：清掉菜单路径，动作由下面的「配置模型」直接给。 */
const noCredentialReason = computed(() => {
  const raw = String(props.facts?.reason ?? "").trim();
  const cleaned = withoutMenuPathHints(raw);
  if (cleaned) return cleaned;
  return quotaExhausted.value
    ? "累计用量上限已用完，这一轮没有开始。"
    : "还没有配置可用的模型凭据，这一轮没有开始。";
});

// -- 主对话模型可用性复核（按需；复用 ModelServicesPanel 的 effective/resolved 口径） --

type ModelProbeState = "idle" | "checking" | "available" | "unavailable" | "error";
const MERGED_CHAT_KEYS = ["main-chat", "general-chat"] as const;
const modelProbe = ref<ModelProbeState>("idle");
const modelProbeReason = ref("");
const modelProbeTarget = ref<{ credentialId: string; modelId: string; connectionName: string } | null>(
  null,
);
let probeSeq = 0;

/**
 * 目录探测的模块级单飞 + 短 TTL：
 * 同一屏可能有多条「未开始（缺凭据）」轮，虚拟列表来回滚动会反复挂载 TurnProcess；
 * 每次挂载都打一次 /api/models/catalog 只会制造请求噪音与状态闪烁。15s 内的同一事实复用一份。
 * 失败不缓存：用户点「重新检查」或下一条轮挂载时仍会重新读真实状态。
 */
const PROBE_CATALOG_TTL_MS = 15_000;
let probeCatalogCache: { at: number; catalog: CatalogResponse } | null = null;
let probeCatalogInFlight: Promise<CatalogResponse> | null = null;
async function loadProbeCatalog(force = false): Promise<CatalogResponse> {
  const now = Date.now();
  if (force) probeCatalogCache = null;
  if (!force && probeCatalogCache && now - probeCatalogCache.at < PROBE_CATALOG_TTL_MS) {
    return probeCatalogCache.catalog;
  }
  if (!probeCatalogInFlight) {
    probeCatalogInFlight = (async () => {
      const { modelCatalogApi } = await import("../services/modelCatalog");
      return modelCatalogApi.getCatalog({ usageKey: "main-chat" });
    })()
      .then((catalog) => {
        probeCatalogCache = { at: Date.now(), catalog };
        return catalog;
      })
      .finally(() => {
        probeCatalogInFlight = null;
      });
  }
  return probeCatalogInFlight;
}

/** 合并行的实际生效目标：effective 优先；缺字段才回退 resolved（与 ModelServicesPanel 同一口径）。 */
function chatTargetOf(catalog: CatalogResponse): {
  available: boolean;
  reason: string;
  target: { credentialId: string; modelId: string; connectionName: string } | null;
} {
  const pick = (key: string) => catalog.usages.find((usage) => usage.usageKey === key) ?? null;
  const primary = pick(MERGED_CHAT_KEYS[0]) ?? pick(MERGED_CHAT_KEYS[1]);
  if (!primary) {
    return { available: false, reason: "模型目录里没有主对话用途的记录", target: null };
  }
  const siblingKey = primary.usageKey === MERGED_CHAT_KEYS[0] ? MERGED_CHAT_KEYS[1] : MERGED_CHAT_KEYS[0];
  const effective = primary.effective ?? pick(siblingKey)?.effective ?? null;
  const connectionName = (credentialId: string | null) =>
    catalog.connections.find((item) => item.credentialId === credentialId)?.name ||
    credentialId ||
    "";
  if (effective) {
    if (!effective.ok || !effective.usable || !effective.credentialId || !effective.modelId) {
      return {
        available: false,
        reason: effective.unavailableReason || "运行时没有解析到可用的主对话模型",
        target: null,
      };
    }
    return {
      available: true,
      reason: "",
      target: {
        credentialId: effective.credentialId,
        modelId: effective.modelId,
        connectionName: connectionName(effective.credentialId),
      },
    };
  }
  const resolved = primary.resolved;
  if (!resolved) {
    return { available: false, reason: "还没有解析出主对话实际使用的模型", target: null };
  }
  if (!resolved.usable) {
    return {
      available: false,
      reason: resolved.unavailableReason || "运行时解析到的模型当前不可用",
      target: null,
    };
  }
  return {
    available: true,
    reason: "",
    target: {
      credentialId: resolved.credentialId,
      modelId: resolved.modelId,
      connectionName: resolved.credentialName || connectionName(resolved.credentialId),
    },
  };
}

/**
 * 按需复核主对话现在到底能不能用（只读目录，不联网）。
 *
 * 读取失败或状态未知都**保留可重查**：不把「没读到」说成不可用，也不把上一次的结论当现在的事实。
 * 切换话题 / 轮次变化 / 组件卸载后，迟到的响应不再写入（请求代次）。
 */
async function probeModelAvailability(force = false): Promise<void> {
  if (!noCredential.value) return;
  const seq = ++probeSeq;
  modelProbe.value = "checking";
  modelProbeReason.value = "";
  try {
    const catalog = await loadProbeCatalog(force);
    if (seq !== probeSeq || !noCredential.value) return;
    const fact = chatTargetOf(catalog);
    modelProbeTarget.value = fact.target;
    modelProbe.value = fact.available ? "available" : "unavailable";
    modelProbeReason.value = fact.reason;
  } catch (error) {
    if (seq !== probeSeq) return;
    modelProbe.value = "error";
    modelProbeReason.value =
      String((error as Error)?.message ?? "").trim() || "没有读到模型状态（可以重试）";
  }
}

/** 只在这类结构化状态出现时复核一次；后续由用户显式「重新检查」触发。 */
watch(
  noCredential,
  (value) => {
    if (value && modelProbe.value === "idle") void probeModelAvailability();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  // 只作废本组件的写入；共享目录缓存不在这里清（其它轮仍可能复用真实读取结果）
  probeSeq += 1;
});

const modelProbeText = computed(() => {
  const target = modelProbeTarget.value;
  switch (modelProbe.value) {
    case "checking":
      return "正在检查主对话现在能不能用…";
    case "available":
      return target
        ? "主对话可用：" + (target.connectionName || target.credentialId) + " / " + target.modelId
        : "主对话可用";
    case "unavailable":
      return "主对话现在不可用：" + (modelProbeReason.value || "还没有可用的模型目标");
    case "error":
      return "没读到模型状态：" + modelProbeReason.value + "（可以重新检查）";
    default:
      return "";
  }
});

/** 「重新发送」只在**模型确认可用**且这一轮的原文本还能找回时出现；是否发送由用户点。 */
const retryText = computed(() => (props.turnId ? (session.userMessageFor(props.turnId)?.content ?? "").trim() : ""));
const canResendAfterFix = computed(
  () => noCredential.value && modelProbe.value === "available" && !!retryText.value,
);
const configureBusy = ref(false);
const resendBusy = ref(false);
const resendNotice = ref("");
let resendSeq = 0;

/** 设置深链：复用全局问题的处理动作（models 分类 + models.panel 锚点），不自动重发。 */
async function configureModel(): Promise<void> {
  if (configureBusy.value) return;
  configureBusy.value = true;
  try {
    await runGlobalIssueAction({
      label: quotaExhausted.value ? "查看用量设置" : "配置模型",
      kind: "settings",
      section: "models",
    });
  } finally {
    configureBusy.value = false;
  }
}

async function resendAfterFix(): Promise<void> {
  const turnId = props.turnId;
  if (!turnId || !canResendAfterFix.value || resendBusy.value) return;
  const seq = ++resendSeq;
  resendBusy.value = true;
  resendNotice.value = "";
  try {
    const ok = await session.retryTurn(turnId);
    if (seq !== resendSeq) return;
    if (!ok) {
      resendNotice.value =
        session.turnActionFeedback[turnId] || session.lastError || "重新发送没有成功（可以再试一次）";
    }
  } finally {
    if (seq === resendSeq) resendBusy.value = false;
  }
}

const STATUS_WORD: Record<string, string> = {
  /**
   * completed 只代表「这一轮回复流程正常结束」，不代表用户目标已完成，
   * 更不代表知识已保存 / 已提交审批（用户要求 §四.1/2/3）。
   * 只有过程区里出现后端确认的等待审批事实时，状态词才升级为「等待审批」。
   */
  completed: "本轮已结束",
  failed: "已失败",
  cancelled: "已停止",
  stopped: "已停止",
  unavailable: "未完成",
  /**
   * 不完整结束（契约 §七 C2）：流在结束标记之前 EOF —— 已确认正文保留，
   * 但这**不是完成**。界面必须说「未完成」，绝不能收成「已完成」的样子。
   */
  incomplete: "未完成",
};

/** 知识提交失败时，稳定 code → 可读原因（与后端 turn_facts 同一套程序字段口径）。 */
const KNOWLEDGE_FAILURE_LABELS: Record<string, string> = {
  evidence_not_found: "引用依据未通过核对",
  evidence_unsupported: "引用依据不足以支持这条结论",
  invalid_scope: "归属范围无效",
  invalid_arguments: "提交参数不合法",
  rejected_content: "这条内容你之前明确拒绝过",
  create_failed: "创建待审批条目失败",
};

/** 这些 code 表示「调用成功，但还在等用户确认」（尚未生效）。 */
const AWAITING_APPROVAL_CODES = new Set([
  "awaiting_user_approval",
  "already_awaiting_approval",
  "resubmitted_for_approval",
]);

function toolIdentity(m: StreamMessage): string {
  return m.presentation?.tool || m.toolName || "";
}
/**
 * 第一层失败/等待结论里的工具名：只用后端给的中文展示名。
 * 原始工具名（web_search 这类内部标识）留给展开后的工具卡，不挤进默认状态行。
 */
function toolTitle(m: StreamMessage): string {
  return m.presentation?.title || "工具";
}
function isKnowledgeProposal(m: StreamMessage): boolean {
  return toolIdentity(m) === "propose_knowledge";
}
/** 这次调用是否「在等用户确认」：只认后端结构化事实，不从文案推断。 */
function isAwaitingApprovalTool(m: StreamMessage): boolean {
  if (m.toolResultStatus === "awaiting_approval") return true;
  return AWAITING_APPROVAL_CODES.has(String(m.toolCode ?? ""));
}
/**
 * 失败调用的默认可读结论（用户要求 §四.6）。
 *
 * 优先用后端稳定 code（知识提交的已知失败原因），其次用类别标签中文；
 * 两者都没有时只说「执行失败」——绝不从 toolError 的中文关键词猜原因，
 * 原始错误原文留在逐项工具卡的展开详情里。
 */
function toolFailureSummary(m: StreamMessage): string {
  if (isKnowledgeProposal(m)) {
    const label = KNOWLEDGE_FAILURE_LABELS[String(m.toolCode ?? "")];
    return label ? `知识提交未成功，${label}` : "知识提交未成功";
  }
  const category = m.toolCategoryLabel ? `（${m.toolCategoryLabel}）` : "";
  const title = toolTitle(m);
  // 拉丁工具名后留一个空格（「grep 执行失败」）；中文标题直接相连（「网络搜索执行失败」）
  const sep = /[A-Za-z0-9]$/.test(title) ? " " : "";
  return `${title}${sep}执行失败${category}`;
}
/** 等待审批的默认可读结论（成功但尚未生效：不说已完成 / 已保存）。 */
function toolAwaitingSummary(m: StreamMessage): string {
  return isKnowledgeProposal(m) ? "知识提交等待你确认（尚未生效）" : `${toolTitle(m)}等待你确认`;
}
/**
 * 文件读取失败的「涉及几个文件」：按真实文件名去重（同名多次失败只算一个）；
 * 没有名称的失败各自计一次（不把未知文件合并成一个，避免少报）。
 */
function fileReadFailureCount(list: StreamMessage[]): number {
  const names = new Set(list.map(fileReadFailureName).filter(Boolean));
  if (names.size) return names.size + list.filter((m) => !fileReadFailureName(m)).length;
  return list.length;
}

const statusWord = computed(() => {
  if (props.running) {
    /**
     * 等待用户选择话题：本对话有 pending 话题申请时，过程区必须说清在等什么，
     * 不能一直显示「运行中 / 正在处理」（等待期间并没有新的生成动作）。
     * 决定后派生值自然消失，状态词恢复既有阶段表达。
     */
    if (session.topicApprovalPending) return "正在等待你选择话题";
    // 只有这条审批**确实内联在本轮过程区**时才说「等待确认」；
    // 非当前轮 / 恢复路径的审批仍由全局状态条说那句话
    if (inlineApproval.value && modalOwnsApproval.value === false) return "等待确认";
    return session.turnPhase === "generating" ? "运行中" : "正在处理";
  }
  if (props.queued) return "等待开始";
  // 结构化事实：凭据不可用导致这一轮**没有开始**（不是「未完成」，也不是「已失败」）。
  // 额度用完按真实原因说，避免和「没配 Key」混为一谈。
  if (noCredential.value) return quotaExhausted.value ? "额度已用完" : "未开始";
  if (props.facts) {
    /**
     * 回复流程正常结束、但确实有「还在等用户确认」的结构化事实时，
     * 第一层说「等待审批」——不宣称已完成 / 已保存（用户要求 §四.2/4）。
     */
    if (props.facts.status === "completed" && awaitingApprovalTools.value.length) {
      return "等待审批";
    }
    return STATUS_WORD[props.facts.status] ?? "已结束";
  }
  if (awaitingApprovalTools.value.length) return "等待审批";
  return "已结束";
});

/**
 * 状态行是否已经给出了「工具 / 调用数量」这一事实。
 *
 * 契约 §1.5 要求「一行简短状态和真实数量」，且同一内容只出现一次：
 * 状态行已经说过数量时，历史抽屉摘要不再重复同一个数字
 * （真机截图缺陷：`已完成 2 次调用 · 2 个阶段 · 2 次调用`）。
 */
const statusHasToolCount = computed(
  () => runningTools.value.length > 0 || (props.running && tools.value.length > 0),
);

/**
 * 状态行里的工具事实（**一行**，不堆状态）。
 *
 * 分层（用户要求 §四.8）：第一层只放「简短状态 + 可读的简短结果」；
 * 阶段数 / 调用数 / 耗时都降为次级信息（抽屉摘要与耗时入口）；
 * 原始错误原文与逐项执行细节只出现在展开后的工具卡里。
 */
const statusDetail = computed(() => {
  const bits: string[] = [];
  if (runningTools.value.length) {
    const label = runningToolLabel.value || "工具";
    bits.push(`${label} · ${runningTools.value.length} 项工具运行中`);
  } else if (props.running && tools.value.length) {
    bits.push(`已完成 ${tools.value.length} 次调用`);
  }
  if (awaitingApprovalTools.value.length) {
    const first = awaitingApprovalTools.value[0];
    bits.push(
      awaitingApprovalTools.value.length === 1
        ? toolAwaitingSummary(first)
        : `${awaitingApprovalTools.value.length} 项操作等待你确认`,
    );
  }
  if (summaryFailedTools.value.length) {
    /**
     * 失败不能只留一个计数：默认可见区给出**可读的结构化结论**（code / 类别标签），
     * 不用 toolError 的原始文本（那是展开详情）。单次可恢复失败不改变整轮状态；
     * 同一次知识提交先失败后重试成功时，以最后一次成功证据为准。
     *
     * 文件读取失败单独收成一句短结论（真实原因 / 下一步在工具卡里，状态行不重复整段）；
     * 其它失败仍按原来的「工具名执行失败（类别）」口径。
     */
    const fileReadFailures = summaryFailedTools.value.filter(isFileReadFailureTool);
    const otherFailures = summaryFailedTools.value.filter((m) => !isFileReadFailureTool(m));
    if (fileReadFailures.length) {
      bits.push(`这次没读到文件内容（${fileReadFailureCount(fileReadFailures)} 个文件）`);
    }
    if (otherFailures.length) {
      const first = toolFailureSummary(otherFailures[0]);
      bits.push(
        otherFailures.length === 1 ? first : `${first}；共 ${otherFailures.length} 项调用未成功`,
      );
    }
  }
  if (cancelledTools.value.length) bits.push(`${cancelledTools.value.length} 项已取消`);
  if (unknownTools.value.length) bits.push(`${unknownTools.value.length} 项结果未收到`);
  return bits.join(" · ");
});

const dataState = computed(() => {
  if (props.running) return "running";
  if (props.queued) return "waiting";
  // 未开始：用警示档（不是成功绿，也不是失败红）
  if (noCredential.value) return "waiting";
  if (props.facts?.status === "failed") return "failed";
  if (props.facts?.status === "cancelled" || props.facts?.status === "stopped") return "stopped";
  // 不完整结束：既不是成功（绿），也不是失败（红）—— 它是「未完成」这一档
  if (props.facts?.status === "incomplete") return "incomplete";
  return "ready";
});

// -- 问题 7：结束原因 + 确实可用的操作 ---------------------------------

/** 后端给的一句话人话原因；没有就是空串（旧记录不伪造原因） */
const reasonLine = computed(() =>
  noCredential.value ? noCredentialReason.value : (props.facts?.reason ?? ""),
);
/**
 * 渲染用的可用动作（K3.4 防御性归一）：
 * 历史或旧留痕里的 cancelled + resend 是一个点不通的死按钮（resend 只对 interrupted
 * 生效），渲染时同样归一成 retry —— 不依赖上游一定已经归一过。
 */
const displayActions = computed<TurnAction[]>(() =>
  normalizeTurnActionsForStatus(
    props.facts?.status,
    props.facts?.reasonCode,
    props.facts?.actions ?? [],
  ),
);
/** 重试要重发的就是这一轮的用户消息：找不到它，按钮就不该出现 */
const retrySource = computed(() => (props.turnId ? session.userMessageFor(props.turnId) : null));
const canRetry = computed(
  () => displayActions.value.includes("retry") && !!retrySource.value?.content.trim(),
);
const canResend = computed(() => displayActions.value.includes("resend"));
const actionButtons = computed<{ key: "retry" | "resend"; label: string }[]>(() => {
  const out: { key: "retry" | "resend"; label: string }[] = [];
  if (canRetry.value) out.push({ key: "retry", label: "重试" });
  if (canResend.value) out.push({ key: "resend", label: "重新发送" });
  return out;
});
/** 后端列了 retry、但本地找不到这一轮的用户消息：说清为什么没有这个入口 */
const actionNote = computed(() =>
  displayActions.value.includes("retry") && !canRetry.value
    ? "找不到这一轮的用户消息，无法重试"
    : "",
);
const actionBusy = computed(
  () => !!props.turnId && (session.turnActionBusy ?? "").startsWith(`${props.turnId}:`),
);
const actionFeedback = computed(() =>
  props.turnId ? (session.turnActionFeedback[props.turnId] ?? "") : "",
);
/** continue 由既有的「继续 / 停止」操作条承担：过程区只提示入口位置，绝不重复出按钮 */
const continueHint = computed(() =>
  displayActions.value.includes("continue") && session.pendingContinue
    ? "继续或停止请用下方的操作条"
    : "",
);
/** 详情（默认折叠）：完整原因 / 错误原文 / 原因码 —— 只放真实拿到的字段 */
const outcomeDetail = computed(() => {
  const facts = props.facts;
  if (!facts) return "";
  return [
    facts.reason ? `原因：${noCredential.value ? noCredentialReason.value : facts.reason}` : "",
    facts.errorText ? `错误：${facts.errorText}` : "",
    facts.reasonCode ? `原因码：${facts.reasonCode}` : "",
    facts.stoppedBy ? `由谁停止：${facts.stoppedBy === "user" ? "你" : "系统"}` : "",
  ]
    .filter(Boolean)
    .join("\n");
});
const hasActions = computed(
  () => actionButtons.value.length > 0 || !!actionNote.value || !!actionFeedback.value,
);
const hasOutcome = computed(
  () => !!reasonLine.value || hasActions.value || !!continueHint.value || noCredential.value,
);

function runAction(kind: "retry" | "resend") {
  const id = props.turnId;
  if (!id || actionBusy.value) return;
  void (kind === "retry" ? session.retryTurn(id) : session.resendTurn(id));
}

// -- 展开历史 ---------------------------------------------------------

const hasDrawer = computed(() => props.items.length > 0 || stages.value.length > 0);
/**
 * 历史抽屉的规模摘要（阶段数 + 调用数）。
 *
 * 「同一内容只出现一次」：状态行已经给出调用数量时，这里只补它没有的阶段数 ——
 * 否则折叠态会出现「已完成 2 次调用 · 2 个阶段 · 2 次调用」（D 的真机截图实测缺陷）。
 * 状态行没有数量（例如完成态只给了最后阶段名）时才补调用数。
 */
const drawerSummary = computed(() => {
  const bits: string[] = [];
  if (stages.value.length) bits.push(`${stages.value.length} 个阶段`);
  if (tools.value.length && !statusHasToolCount.value) bits.push(`${tools.value.length} 次调用`);
  return bits.join(" · ");
});

/**
 * legacy 平铺的条目：运行中把最后一句中间话留给上面的「当前说明」显示，
 * 避免同一段文字在折叠头与历史里各出现一次。
 */
const legacyItems = computed(() => {
  if (!props.running) return props.items;
  // 正在显示的那一条（未归属的生成中文字）不再在历史里重复一遍
  const live = unassignedInterims.value[unassignedInterims.value.length - 1];
  if (!live) return props.items;
  return props.items.filter((m) => m.id !== live.id);
});

/** legacy 平铺：一行叙事收纳它之后的调用卡（不伪造阶段） */
const legacyGroups = computed(() =>
  groupTurnItems(legacyItems.value).map((group) =>
    group.kind === "stage"
      ? { key: group.narrative.id, narrative: group.narrative, lines: [] as StreamMessage[], calls: group.calls }
      : {
          key: `loose_${group.items[0]?.id ?? "x"}`,
          narrative: null,
          lines: group.items,
          calls: [] as StreamMessage[],
        },
  ),
);

// -- 内联审批（复用既有 approvals store，绝不自己发请求） --------------

const inlineApproval = computed(() => {
  // 对话页由统一审批弹窗接管提交按钮（D 的层挂载时置位）：内联卡让位，
  // 避免同一时刻出现两套按钮；其他页面该标志为 false，行为不变。
  if (approvals.inlineSuppressed) return null;
  if (!props.running || !props.turnId) return null;
  // 只有「当前正在跑的这一轮」才内联；非当前轮 / 过期 / 恢复路径仍走全局入口
  if (session.activeTurnId !== props.turnId) return null;
  const current = approvals.current;
  if (!current) return null;
  if (current.turnId && current.turnId !== props.turnId) return null;
  return current;
});

const APPROVAL_KIND_LABELS: Record<string, string> = {
  tool_create: "工具创建审批",
  credential_grant: "凭据授权审批",
  high_impact_knowledge: "高影响知识确认",
  tool_execution: "需要你确认的操作",
  computer: "电脑操作审批",
  dependency_install: "安装依赖",
};

const approvalTitle = computed(() =>
  inlineApproval.value
    ? (APPROVAL_KIND_LABELS[inlineApproval.value.kind] ?? "需要你确认的操作")
    : "",
);
/** 共用事实里也带着标题用的 kind；这里只取一次，供模板与提交复用 */
const inlineFacts = computed(() => approvalFacts(inlineApproval.value));
const approvalBusy = computed(
  () => !!inlineApproval.value && approvals.responding === inlineApproval.value.approval_id,
);

/** 子 agent 预算（内联卡里也能改后批准） */
const approvalBudget = ref<ApprovalBudget | null>(null);
watch(
  () => inlineApproval.value?.approval_id,
  () => {
    approvalBudget.value = inlineFacts.value?.budget ?? null;
  },
  { immediate: true },
);

function respond(decision: "approved" | "rejected") {
  const item = inlineApproval.value;
  if (!item) return;
  const facts = inlineFacts.value;
  const overrides =
    decision === "approved" && facts?.isSubagentCreate
      ? {
          subagent_budget: {
            max_iterations: approvalBudget.value?.maxIterations ?? facts.budget?.maxIterations ?? 5,
            max_tokens: approvalBudget.value?.maxTokens ?? facts.budget?.maxTokens ?? 100000,
            output_limit_chars:
              approvalBudget.value?.outputLimitChars ?? facts.budget?.outputLimitChars ?? 2000,
          },
        }
      : undefined;
  // 按 approval_id 应答：绝不误伤队列里的下一项（重复点击由 store 挡住）
  void approvals.respondById(item.approval_id, decision, overrides);
}

/**
 * 用户**显式**要求看完整信息（区别于 enqueue 的 autoOpen）。
 *
 * 契约 §1.3 第 1 项：当前轮的审批必须「在同一个过程区域内自动展示说明、真实操作信息
 * **与操作按钮**」。所以内联卡接管这条审批期间要**抑制 autoOpen** —— 弹窗一自动显示，
 * 按钮就会按 id 让位给弹窗，过程区里只剩一句说明。
 * 只有用户点了「查看完整信息」才把按钮交给弹窗。
 */
const fullViewRequested = ref(false);

/** 「查看完整信息」：把这条交给原弹窗（内联卡按钮让位，复用既有 claim 机制） */
function openFull() {
  const item = inlineApproval.value;
  if (!item) return;
  fullViewRequested.value = true;
  approvals.showFull(item.approval_id);
}

/** 内联声明：本组件显示这条审批的按钮时，全局入口 / 弹窗让位（按 approval_id 门控） */
const claimedId = computed(() => inlineApproval.value?.approval_id ?? null);
/**
 * 弹窗正在显示这一条、**并且是用户显式点开的** → 内联卡不再显示批准/拒绝
 * （同一 approval_id 只有一套有效按钮）。弹窗被「稍后处理」/ Esc 收起后，
 * 内联卡重新声明并接管。
 */
const modalOwnsApproval = computed(() => {
  const id = claimedId.value;
  return (
    !!id &&
    fullViewRequested.value &&
    approvals.visible &&
    approvals.current?.approval_id === id
  );
});
const inlineOwnsButtons = computed(() => !!claimedId.value && !modalOwnsApproval.value);

/** 上一次声明/接管的审批 id：换了一条就释放旧声明并清掉「显式查看」标记 */
let lastClaimedId: string | null = null;

watch(
  [claimedId, () => approvals.visible, () => approvals.current?.approval_id ?? ""],
  ([id]) => {
    if (id !== lastClaimedId) {
      if (lastClaimedId) approvals.releaseInline(lastClaimedId);
      fullViewRequested.value = false;
      lastClaimedId = id;
    }
    if (!id) return;
    // 弹窗没显示（含「稍后处理」/ Esc 之后）→ 内联卡是唯一的按钮；显式查看标记随之作废
    if (!approvals.visible) fullViewRequested.value = false;
    /**
     * 内联卡接管期间抑制 autoOpen：弹窗不自动弹，按钮留在过程区。
     * 用户随后仍可用「查看完整信息」显式打开弹窗（那时按钮才交给弹窗）。
     */
    if (approvals.visible && approvals.current?.approval_id === id && !fullViewRequested.value) {
      approvals.defer();
    }
    if (modalOwnsApproval.value) approvals.releaseInline(id);
    else approvals.claimInline(id);
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  const id = claimedId.value;
  if (id) approvals.releaseInline(id);
});
</script>

<template>
  <section
    class="turn-process"
    data-qio-fit
    :class="{ open: historyOpen, running }"
    :data-state="dataState"
    :data-turn="turnId || undefined"
    data-test="turn-process"
    aria-label="本轮过程"
  >
    <!--
      过程区**不建立自己的滚动视口**：历史抽屉与工具详情展开后就在消息流这同一层
      阅读区里长高（同一连续阅读区只保留一层主要纵向滚动）。
      data-qio-fit 是宽度链的边界保护：过程内容不得撑出消息列。
    -->
    <!-- 状态行：系统事实。展开按钮与耗时入口是两个独立控件（不能嵌套按钮） -->
    <div class="tp-status" data-test="turn-process-status">
      <button
        class="tp-toggle"
        type="button"
        data-test="turn-process-toggle"
        :aria-expanded="historyOpen ? 'true' : 'false'"
        v-qio-tip="historyOpen ? '收起过程历史' : '展开过程历史'"
        @click="toggleHistory"
      >
        <span class="tp-dot" aria-hidden="true"></span>
        <!-- 未开始：结构化终态（缺凭据）用与审批一致的警示图标，不是成功绿 / 失败红 -->
        <span
          v-if="noCredential"
          class="tp-warn"
          aria-hidden="true"
          data-test="turn-process-warning"
        >!</span>
        <span class="tp-state">{{ statusWord }}</span>
        <span v-if="statusDetail" class="tp-detail">{{ statusDetail }}</span>
        <span v-if="hasDrawer" class="tp-chev" aria-hidden="true">{{ historyOpen ? "▾" : "▸" }}</span>
      </button>
      <!--
        耗时入口：这里**不传 status** —— 状态词由过程区状态行唯一负责，面板只输出「耗时 X」。
        （注释里不写状态词本身：DOM 文本计数断言不该被注释污染。）
      -->
      <!-- 未开始（缺凭据）：总耗时移入按需详情，状态行只留「未开始」与下一步 -->
      <span
        v-if="turnId && !running && !noCredential"
        class="tp-duration"
        data-test="turn-process-duration"
      >
        <TurnTimingPanel
          :turn-id="turnId"
          :duration-ms="facts?.durationMs ?? null"
          :queue-ms="facts?.queueMs ?? null"
        />
      </span>
      <span v-if="hasDrawer && drawerSummary" class="tp-count mono">{{ drawerSummary }}</span>
    </div>

    <!-- 问题 7：失败 / 停止的一句话原因 + 确实可用的操作；详情默认折叠 -->
    <div v-if="hasOutcome" class="tp-outcome" data-qio-fit data-test="turn-process-outcome">
      <p v-if="reasonLine" class="tp-reason" data-test="turn-process-reason">{{ reasonLine }}</p>
      <div v-if="hasActions" class="tp-outcome-actions" data-test="turn-process-actions">
        <button
          v-for="action in actionButtons"
          :key="action.key"
          class="qio-btn quiet"
          type="button"
          :data-test="`turn-process-action-${action.key}`"
          :disabled="actionBusy"
          :aria-busy="actionBusy ? 'true' : undefined"
          @click="runAction(action.key)"
        >
          {{ action.label }}
        </button>
        <span v-if="actionNote" class="tp-outcome-note" data-test="turn-process-action-note">
          {{ actionNote }}
        </span>
      </div>
      <!--
        未开始（缺凭据）的就地恢复：配置模型走真实设置深链；模型可用且原轮文本可恢复时
        才给用户主动的「重新发送」（走 session.retryTurn，保留附件与 retry_of_turn_id）。
        设置返回不自动重发；读取失败 / 未知保留可重查。
      -->
      <div v-if="noCredential" class="tp-fix" data-qio-fit data-test="turn-process-credential-fix">
        <!-- #16：额度用完的「下一步」是去用量设置，而不是重新配一把 Key。 -->
        <p v-if="quotaExhausted" class="tp-fix-quota" role="status" data-test="turn-process-quota">
          这条连接的累计用量上限已用完。提高上限（或换一条可用连接）后，可以回到这里重新发送；
          不需要重新配置 API Key。
        </p>
        <p class="tp-fix-probe" role="status" data-test="turn-process-model-probe">
          {{ modelProbeText }}
        </p>
        <div class="tp-outcome-actions" data-test="turn-process-fix-actions">
          <button
            class="qio-btn"
            type="button"
            data-test="turn-process-action-configure-model"
            :disabled="configureBusy || actionBusy"
            @click="configureModel"
          >
            {{ quotaExhausted ? "打开用量设置" : "配置模型" }}
          </button>
          <button
            v-if="canResendAfterFix"
            class="qio-btn primary"
            type="button"
            data-test="turn-process-action-resend"
            :disabled="resendBusy || actionBusy"
            :aria-busy="resendBusy ? 'true' : undefined"
            @click="resendAfterFix"
          >
            重新发送
          </button>
          <button
            v-if="modelProbe === 'error' || modelProbe === 'unavailable'"
            class="qio-btn quiet"
            type="button"
            data-test="turn-process-action-recheck"
            @click="probeModelAvailability(true)"
          >
            重新检查
          </button>
          <span
            v-if="!retryText"
            class="tp-outcome-note"
            data-test="turn-process-resend-missing"
          >找不到这一轮的用户消息：请从原话题重新发送</span>
        </div>
        <p v-if="resendNotice" class="tp-outcome-err" role="status" data-test="turn-process-resend-error">
          {{ resendNotice }}
        </p>
      </div>
      <p
        v-if="continueHint"
        class="tp-outcome-hint"
        data-qio-fit
        data-test="turn-process-continue-hint"
      >
        {{ continueHint }}
      </p>
      <p v-if="actionFeedback" class="tp-outcome-err" role="status" data-test="turn-process-action-error">
        {{ actionFeedback }}
      </p>
      <details
        v-if="outcomeDetail || noCredential"
        class="tp-outcome-detail"
        data-qio-fit
        data-test="turn-process-outcome-detail"
      >
        <summary>详情</summary>
        <!-- 不再套一层 160px 的小滚动窗口：详情在同一阅读区里自然展开 -->
        <pre v-if="outcomeDetail" class="tp-outcome-pre mono" data-qio-fit>{{ outcomeDetail }}</pre>
        <!-- 未开始：计时数据保留，但只在按需详情里出现（状态行不占位） -->
        <div
          v-if="noCredential && turnId"
          class="tp-outcome-timing"
          data-test="turn-process-outcome-timing"
        >
          <TurnTimingPanel
            :turn-id="turnId"
            :duration-ms="facts?.durationMs ?? null"
            :queue-ms="facts?.queueMs ?? null"
          />
        </div>
      </details>
    </div>

    <!-- 当前阶段：名字 + 最新说明，突出显示；逐项调用在独立开关后面（默认收起） -->
    <div v-if="currentStage" class="tp-current" data-qio-fit data-test="turn-process-current">
      <div class="tp-cur-name serif">{{ currentStage.name || "当前阶段" }}</div>
      <p v-if="currentNote" class="tp-cur-text" data-qio-fit>{{ currentNote }}</p>
      <div v-if="currentStageTools.length" class="tp-cur-detail">
        <button
          class="tp-cur-detail-toggle"
          type="button"
          data-test="turn-process-stage-toggle"
          :aria-expanded="stageDetailOpen ? 'true' : 'false'"
          v-qio-tip="stageDetailOpen ? '收起本阶段明细' : '展开本阶段明细'"
          @click="toggleStageDetail"
        >
          <span class="tp-chev" aria-hidden="true">{{ stageDetailOpen ? "▾" : "▸" }}</span>
          <span>{{ stageDetailOpen ? "收起本阶段明细" : currentStageDetailLabel }}</span>
        </button>
        <div v-if="stageDetailOpen" class="tp-cur-detail-body" data-test="turn-process-stage-tools">
          <MessageItem v-for="m in currentStageTools" :key="m.id" :message="m" />
        </div>
      </div>
    </div>
    <!-- legacy（没有阶段）：未归属的生成中说明就是「当前说明」 -->
    <div
      v-else-if="running && looseLiveNote"
      class="tp-current"
      data-qio-fit
      data-test="turn-process-current"
    >
      <p class="tp-cur-text" data-qio-fit>{{ looseLiveNote }}</p>
    </div>

    <!-- 内联审批：事实与弹窗共用 ApprovalFacts；同一 approval_id 只有一套有效按钮 -->
    <div
      v-if="inlineApproval"
      class="tp-approval"
      data-qio-fit
      data-test="turn-process-approval"
      role="group"
    >
      <div class="tp-ap-head">
        <span class="tp-ap-mark" aria-hidden="true">!</span>
        <span class="tp-ap-title serif">{{ approvalTitle }}</span>
      </div>
      <ApprovalFacts
        :item="inlineApproval"
        :budget="approvalBudget"
        @update:budget="approvalBudget = $event"
      />
      <p v-if="approvals.error" class="tp-ap-err" role="status">{{ approvals.error }}</p>
      <div class="tp-ap-actions">
        <template v-if="inlineOwnsButtons">
          <button
            class="qio-btn"
            type="button"
            data-test="turn-process-approval-full"
            @click="openFull"
          >
            查看完整信息
          </button>
          <button
            class="qio-btn"
            type="button"
            data-test="turn-process-approval-reject"
            :disabled="approvalBusy"
            :aria-busy="approvalBusy ? 'true' : undefined"
            @click="respond('rejected')"
          >
            拒绝
          </button>
          <button
            class="qio-btn primary"
            type="button"
            data-test="turn-process-approval-allow"
            :disabled="approvalBusy"
            :aria-busy="approvalBusy ? 'true' : undefined"
            @click="respond('approved')"
          >
            允许
          </button>
        </template>
        <p v-else class="tp-ap-inmodal" data-test="turn-process-approval-in-modal">
          这次确认已经在完整窗口中打开：按钮在那里，这里不再重复一套。
        </p>
      </div>
    </div>

    <!-- 可展开历史：阶段顺序 + 历次说明 + 关联工具；legacy 记录平铺。
         收起时整块不渲染（DOM 里不存在）——「同一内容只出现一次」也包括不可见的重复。 -->
    <div v-if="hasDrawer && historyOpen" class="tp-drawer open" data-test="turn-process-history">
      <div class="tp-drawer-clip">
        <div class="tp-drawer-body" data-qio-fit>
          <template v-if="stages.length">
            <section v-for="stage in historyStages" :key="stage.stageId" class="tp-stage">
              <div class="tp-stage-head">
                <span class="tp-stage-index mono">{{ stage.index }}</span>
                <span class="tp-stage-name serif">{{ stage.name || "过程" }}</span>
                <span class="tp-stage-state mono" :data-state="stage.status">
                  {{ stage.status === "done" ? "已完成" : "进行中" }}
                </span>
              </div>
              <!-- 阶段说明（含 STAGE.text 与工具轮中间话）：一个阶段一个列表，各出现一次 -->
              <p
                v-for="note in notesForStage(stage)"
                :key="note.narrativeId || note.text"
                class="tp-note"
                :data-kind="note.kind"
                data-qio-fit
              >
                {{ note.text }}
              </p>
              <MessageItem v-for="m in toolsOf(stage.stageId)" :key="m.id" :message="m" />
            </section>
            <!-- 当前阶段更早的说明：运行中也能回看（最新一条在上面突出显示） -->
            <section v-if="currentStageEarlierNotes.length" class="tp-stage" data-test="turn-process-current-notes">
              <div class="tp-stage-head">
                <span v-if="currentStage" class="tp-stage-index mono">{{ currentStage.index }}</span>
                <span class="tp-stage-name serif">{{ currentStage?.name || "当前阶段" }}</span>
                <span class="tp-stage-state mono" data-state="running">{{ currentStageEarlierLabel }}</span>
              </div>
              <p
                v-for="note in currentStageEarlierNotes"
                :key="note.narrativeId || note.text"
                class="tp-note"
                :data-kind="note.kind"
              >
                {{ note.text }}
              </p>
            </section>
            <section v-if="looseTools.length || looseInterims.length" class="tp-stage">
              <div class="tp-stage-head">
                <span class="tp-stage-name serif">整轮</span>
                <span class="tp-stage-state mono" data-state="loose">没有阶段归属</span>
              </div>
              <MessageItem v-for="m in looseInterims" :key="m.id" :message="m" />
              <MessageItem v-for="m in looseTools" :key="m.id" :message="m" />
            </section>
          </template>
          <template v-else>
            <div v-for="group in legacyGroups" :key="group.key" class="tp-legacy">
              <NarrativeStage v-if="group.narrative" :narrative="group.narrative" :calls="group.calls">
                <MessageItem v-for="m in group.calls" :key="m.id" :message="m" />
              </NarrativeStage>
              <template v-else>
                <MessageItem v-for="m in group.lines" :key="m.id" :message="m" />
              </template>
            </div>
          </template>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* 过程区 = 一轮里唯一的「过程」容器：一条极淡的轨，内容收在里面 */
.turn-process {
  margin: 2px 0 6px;
  border-left: 1px solid var(--border-subtle);
  padding-left: 2px;
}
.turn-process[data-state="failed"] {
  border-left-color: var(--border-danger);
}
.turn-process[data-state="incomplete"] {
  border-left-color: var(--warning);
}
.tp-status {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  flex-wrap: wrap;
  padding: 3px 2px;
}
.tp-toggle {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  min-width: 0;
  gap: var(--sp-2);
  background: none;
  border: none;
  padding: 3px 4px;
  font: inherit;
  color: inherit;
  text-align: left;
  cursor: pointer;
  border-radius: var(--qio-ui-radius);
}
.tp-toggle:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}
.tp-dot {
  flex: 0 0 auto;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-faint);
  align-self: center;
}
.turn-process[data-state="running"] .tp-dot {
  background: var(--link);
}
.turn-process[data-state="waiting"] .tp-dot {
  background: var(--warning);
}
.turn-process[data-state="failed"] .tp-dot {
  background: var(--danger);
}
.turn-process[data-state="stopped"] .tp-dot {
  background: var(--text-faint);
}
.turn-process[data-state="incomplete"] .tp-dot {
  background: var(--warning);
}
.turn-process[data-state="ready"] .tp-dot {
  background: var(--success);
}
.tp-state {
  font-family: var(--sans);
  font-size: var(--fs-sm);
  color: var(--text-secondary);
}
/* 未开始（缺凭据）的警示图标：与审批卡的警示标记同一套（! + 警示色圆底） */
.tp-warn {
  flex: 0 0 auto;
  align-self: center;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--warning);
  color: var(--bg-surface);
  font-family: var(--sans);
  font-size: 10px;
  font-weight: 700;
  line-height: 1;
}
.turn-process[data-state="waiting"] .tp-state {
  color: var(--warning);
}
.turn-process[data-state="running"] .tp-state {
  color: var(--text-strong);
}
.turn-process[data-state="failed"] .tp-state {
  color: var(--danger);
}
.turn-process[data-state="incomplete"] .tp-state {
  color: var(--warning);
}
.tp-detail {
  font-family: var(--sans);
  font-size: var(--fs-sm);
  /* 05：调用次数属于必须读清的事实；仍比主状态低一级（字号 / 字重），不用浅灰。 */
  color: var(--text-secondary);
  /* 长工具名 / 长结论在窄窗口任意位置折行：状态与展开入口不被挤出可见区 */
  min-width: 0;
  overflow-wrap: anywhere;
}
.tp-chev {
  font-size: 10px;
  color: var(--text-faint);
}
.tp-count {
  font-size: var(--fs-xs);
  /* 05：阶段数 / 调用数可读，但因字号更小仍低于主状态。 */
  color: var(--text-secondary);
}
.tp-duration {
  display: inline-flex;
  align-items: baseline;
}
/* 未开始（缺凭据）的就地恢复：配置模型 / 重新发送 / 重新检查 */
.tp-fix {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin: 2px 0 2px 4px;
  padding-left: var(--sp-3);
  border-left: 1px solid var(--border-warning, var(--warning));
}
.tp-fix-probe {
  margin: 0;
  min-width: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
/* #16：额度用完的说明比「没配 Key」更具体：给的是额度与下一步，不是配置入口。 */
.tp-fix-quota {
  margin: 0;
  min-width: 0;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.tp-outcome-timing {
  margin-top: var(--sp-2);
  display: flex;
  flex-direction: column;
}
/* 结束原因与可用操作：失败/停止时最该先看到的东西 */
.tp-outcome {
  min-width: 0;
  margin: 2px 0 2px 4px;
  padding-left: var(--sp-3);
  border-left: 1px solid var(--border-danger);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.turn-process[data-state="stopped"] .tp-outcome {
  border-left-color: var(--border-strong);
}
/* 未完成：不是失败也不是正常结束 —— 用警示色，原因文字保持可读 */
.turn-process[data-state="incomplete"] .tp-outcome {
  border-left-color: var(--warning);
}
.tp-reason {
  margin: 0;
  font-family: var(--sans);
  font-size: var(--fs-sm);
  color: var(--danger);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.turn-process[data-state="stopped"] .tp-reason {
  color: var(--text-secondary);
}
.turn-process[data-state="incomplete"] .tp-reason {
  color: var(--text-secondary);
}
.tp-outcome-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}
.tp-outcome-note {
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.tp-outcome-hint {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.tp-outcome-err {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--danger);
}
.tp-outcome-detail {
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.tp-outcome-detail > summary {
  cursor: pointer;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  list-style: none;
}
.tp-outcome-detail > summary::-webkit-details-marker {
  display: none;
}
.tp-outcome-detail > summary::before {
  content: "›";
  display: inline-block;
  color: var(--text-muted);
  transition: transform var(--dur-toggle) var(--ease);
}
.tp-outcome-detail[open] > summary::before {
  transform: rotate(90deg);
}
.tp-outcome-detail > summary:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}
/* 详情全文在同一阅读区里自然展开：
   以前 max-height:160px + overflow:auto 会把一段错误原因切成第二个小滚动窗口
   （契约 §1.5：同一连续阅读区只保留一层主要纵向滚动）。 */
.tp-outcome-pre {
  margin: 6px 0 0;
  padding: 8px 10px;
  max-width: 100%;
  background: var(--bg-inset);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-secondary);
  /* 软换行：长路径 / 长错误原文在视觉上折行，不建立横向滚动范围 */
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}
/* 当前阶段：突出但不喧哗 */
.tp-current {
  min-width: 0;
  margin: 2px 0 2px 4px;
  padding-left: var(--sp-3);
  border-left: 1px solid var(--border-strong);
}
.tp-cur-name {
  font-size: var(--fs-base);
  color: var(--text-strong);
  line-height: 1.6;
}
.tp-cur-text {
  margin: 1px 0 2px;
  font-size: var(--fs-sm);
  color: var(--text-secondary);
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.tp-cur-detail {
  margin-top: 2px;
}
.tp-cur-detail-toggle {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  background: none;
  border: none;
  padding: 2px 0;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  cursor: pointer;
  border-radius: var(--qio-ui-radius);
}
.tp-cur-detail-toggle:hover {
  color: var(--text-secondary);
}
.tp-cur-detail-toggle:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}
.tp-cur-detail-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 2px;
}
/* 内联审批：真实操作信息 + 与弹窗共用的按钮门控 */
.tp-approval {
  margin: var(--sp-2) 0 var(--sp-2) var(--sp-3);
  padding: var(--sp-3);
  max-width: min(560px, 100%);
  background: var(--bg-elevated);
  border: 1px solid var(--warning);
  border-radius: var(--qio-ui-radius);
  box-shadow: var(--shadow-1);
}
.tp-ap-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}
.tp-ap-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--warning);
  color: var(--bg-base);
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 700;
}
.tp-ap-title {
  font-size: var(--fs-base);
  color: var(--text-strong);
}
.tp-ap-err {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--danger);
}
.tp-ap-actions {
  display: flex;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
  flex-wrap: wrap;
}
.tp-ap-inmodal {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  line-height: 1.6;
}
/* 展开历史：0fr→1fr 网格行做真实高度过渡（与工具卡一致） */
.tp-drawer {
  display: grid;
  grid-template-rows: 0fr;
  transition: grid-template-rows var(--dur-toggle) var(--ease);
}
.tp-drawer.open {
  grid-template-rows: 1fr;
}
.tp-drawer-clip {
  /* 纯裁剪（0fr→1fr 折叠过渡）：overflow: clip 不建立滚动容器，
     程序性滚动也做不到。 */
  overflow: clip;
  min-height: 0;
}
.tp-drawer-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-2) 0 var(--sp-1) var(--sp-3);
}
.tp-stage {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.tp-stage-head {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
}
.tp-stage-index {
  font-size: var(--fs-xs);
  color: var(--text-secondary);
}
.tp-stage-name {
  font-size: var(--fs-sm);
  color: var(--text-secondary);
}
.tp-stage-state {
  font-size: var(--fs-xs);
  /* 05：已完成 / 进行中必须能直接读清；失败 / 等待由上面的过程状态行负责。 */
  color: var(--text-secondary);
}
.tp-stage-state[data-state="running"] {
  color: var(--link);
}
.tp-note {
  margin: 0 0 0 var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--text-muted);
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.tp-note[data-kind="warning"] {
  color: var(--warning);
}
.tp-legacy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
@media (prefers-reduced-motion: reduce) {
  .tp-drawer {
    transition: none;
  }
}
</style>
