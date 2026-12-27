<script setup lang="ts">
import { vQioTip } from "../composables/useQioTip";
import { computed, ref } from "vue";
import MarkdownContent from "./MarkdownContent.vue";
import ToolCreationCard from "./ToolCreationCard.vue";
import IntentExecutionMessage from "./IntentExecutionMessage.vue";
import InternalProgramMessage, { type ProgramMessageKind } from "./InternalProgramMessage.vue";
import AttachmentChip from "./AttachmentChip.vue";
import CardReferenceChip from "./CardReferenceChip.vue";
import { attachmentPreviewAvailabilityOf, mediaFactsOf } from "./mediaFacts";
import { fileReadFailureOf } from "./toolFailureFacts";
import { splitSystemAnnotation, useSessionStore } from "../stores/session";
import { useEventStore } from "../stores/events";
import { useUiStore } from "../stores/ui";
import type { MessageAttachment, MessageMediaFact, StreamMessage } from "../stores/session";
import {
  hasExecutionTaskLocator,
  isExecutionTaskLocatable,
  locateExecutionTask,
} from "./conversation/taskLocator";
import {
  hasConversationPreviewOpener,
  hasConversationReplyCodeOpener,
  openConversationPreview,
  openConversationReplyCode,
  previewTargetForAttachment,
} from "./conversation/previewBridge";
import { normalizeCardRefs, type CardReferenceSummary } from "../services/cardReferences";
import {
  addPendingAttachment,
  pickBrowserFile,
  pickLocalPath,
  prepareAttachment,
  relocateAttachment,
  retryAttachment,
  uploadAttachment,
  waitUntilSettled,
  type AttachmentRef,
} from "../services/attachments";

const props = defineProps<{ message: StreamMessage; showTopic?: boolean }>();
/**
 * 卡片引用（R29 契约 §3.3）：服务端随消息返回的轻量摘要，可能不存在。
 * 这里只读不写 —— StreamMessage 的形状由主 Agent 维护，本组件按「可选字段」消费，
 * 旧消息 / 老后端没有这个字段时什么都不渲染。
 */
const emit = defineEmits<{ (e: "open-card-ref", reference: CardReferenceSummary): void }>();
const cardRefs = computed<CardReferenceSummary[]>(() => {
  const raw = (props.message as unknown as { cardRefs?: unknown; card_refs?: unknown });
  return normalizeCardRefs(raw.cardRefs ?? raw.card_refs);
});
const session = useSessionStore();
const events = useEventStore();
const ui = useUiStore();

/**
 * token 下缀：只显示「这条消息所属 turn」的用量（turn_id 归属），
 * 且只在开发者模式显示。后端当前只提供单 turn 总 token，
 * 没有 input/output 分解就不显示分解数字（不编造）。
 */
const tokText = computed(() => {
  if (!ui.developerMode) return "";
  const usage = events.turnUsageFor(props.message.turnId);
  if (!usage) return "";
  return `token ${usage.tokens.toLocaleString("en-US")}`;
});

/**
 * 意图执行记录（R2 契约 §四）：只认服务端字段 —— content_type 命中且带 intent_execution 对象。
 * 缺对象时返回 null，按普通消息降级（不按文本前缀/关键词猜）。
 */
const intentExecution = computed(() =>
  props.message.contentType === "intent_execution" ? (props.message.intentExecution ?? null) : null,
);

/**
 * 程序生成的消息（R5 / 2026-12-10 实测返修）。
 *
 * 互动提交轮（board_submission）、意图续作轮（intent_execution）与问答续作轮
 * （question_resume，正文是原请求 + 答案的内部指令）的 user 消息正文是
 * **程序内部提示**（板面 id / 提交 id / 意图 id / 尝试次数 / 授权版本），不是用户说的话：
 * - 有服务端 intent_execution 展示对象的记录仍交给 IntentExecutionMessage（状态与经过）；
 * - 没有展示对象（或板面提交）时**绝不回退成用户气泡**，统一用 InternalProgramMessage
 *   的固定标签 + 可读摘要（不显示任何内部编号与原始提示）。
 * 只认服务端 content_type，不按文本前缀猜；历史旧消息（content_type=text）保持原样。
 */
const programMessageKind = computed<ProgramMessageKind | null>(() => {
  if (props.message.contentType === "board_submission") return "board_submission";
  if (props.message.contentType === "intent_execution") return "intent_execution";
  // 问答续作轮：正文是「原请求 + 答案」的内部指令，绝不能在聊天区当用户消息展示。
  if (props.message.contentType === "question_resume") return "question_resume";
  return null;
});

const open = ref(false);
/** 本次会话新产生的消息：最多一次很短的入场；历史消息不带这个标记 */
const isFresh = computed(() => session.freshIds.includes(props.message.id));
/** 复制结果：只有真的写进剪贴板才显示「已复制」 */
const copyState = ref<"idle" | "ok" | "fail">("idle");
let copyTimer: ReturnType<typeof setTimeout> | null = null;

const copyLabel = computed(() => {
  if (copyState.value === "ok") return "已复制";
  if (copyState.value === "fail") return "复制失败";
  return "复制";
});

/** 复制消息内容；剪贴板不存在或写入被拒绝时给出失败反馈，由用户手动选择复制 */
async function copyContent() {
  const text = props.message.content ?? "";
  if (!text) return;
  let ok = false;
  try {
    const cb = navigator.clipboard;
    if (cb && typeof cb.writeText === "function") {
      await cb.writeText(text);
      ok = true;
    }
  } catch {
    ok = false;
  }
  copyState.value = ok ? "ok" : "fail";
  if (copyTimer) clearTimeout(copyTimer);
  copyTimer = setTimeout(() => {
    copyState.value = "idle";
    copyTimer = null;
  }, ok ? 1600 : 2400);
}

/** 呈现优先：title 兜底工具名 */
const toolTitle = computed(
  () => props.message.presentation?.title || props.message.toolName || "工具调用",
);

/**
 * 工具卡状态：运行中就说运行中，不为「还在跑」画一个 ✓。
 * 用户必须能分辨「正在执行」与「已完成」（spec 第 32~34 条）。
 *
 * 数据模型里区分五种语义（运行中 / 成功 / 失败 / 已取消 / 结果未收到）；
 * 视觉上沿用既有的卡片状态（取消与未知复用最接近的失败外观），
 * 但文案必须说出真实状态 —— 「取消」不是「失败」，「结果未收到」也不是。
 */
const toolState = computed<
  "running" | "success" | "failed" | "cancelled" | "unknown" | "awaiting_approval"
>(() => {
  if (props.message.toolStatus) return props.message.toolStatus;
  // 老数据（历史 / 测试构造的消息）没有 toolStatus：按旧字段兜底
  if (props.message.toolRunning === true) return "running";
  return props.message.toolOk === false ? "failed" : "success";
});
const toolRunning = computed(() => toolState.value === "running");
/**
 * 调用成功、但仍在等用户确认（知识提交等）：不能说「已完成 / 已保存」。
 * 只认后端结构化事实（ToolStatus 或 ToolResult.status 原值），不从文案推断。
 */
const toolAwaitingApproval = computed(() => {
  if (toolState.value === "awaiting_approval") return true;
  return toolState.value === "success" && props.message.toolResultStatus === "awaiting_approval";
});
const toolFailed = computed(
  () =>
    !toolRunning.value &&
    !toolAwaitingApproval.value &&
    toolState.value !== "success",
);
const toolMark = computed(() => {
  if (toolRunning.value) return "◌";
  if (toolAwaitingApproval.value) return "◷";
  if (toolState.value === "cancelled") return "⊘";
  if (toolState.value === "unknown") return "?";
  return toolFailed.value ? "✕" : "✓";
});
/**
 * 卡片上的状态徽标：运行中 / 已取消 / 等待审批由语义决定；
 * 其余（成功、失败）沿用工具自己的呈现文案，没有就不显示（不制造噪声）。
 */
const toolStateLabel = computed(() => {
  if (toolRunning.value) return "运行中";
  if (toolState.value === "cancelled") return "已取消";
  if (toolAwaitingApproval.value) return "等待审批";
  return props.message.presentation?.status || "";
});

/** 耗时：只有拿得到且有意义（≥0.1s）时才显示，不编造数字 */
const durationText = computed(() => {
  const ms = props.message.toolDurationMs;
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 100) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
});

/**
 * 工具失败时卡片上的一行结论（完整错误仍在折叠详情里）。
 *
 * 上限从 60 放到 120 字：60 字会吃掉「列目录失败：[WinError 3] …」这类真正
 * 有信息量的原因，用户只看到一句笼统的「这次执行没有成功」，等于又静默了一次。
 */
const FAILURE_LINE_LIMIT = 120;
/** 知识提交失败：稳定 code → 可读原因（与过程区同一套程序字段口径，不猜错误文本）。 */
const KNOWLEDGE_FAILURE_LABELS: Record<string, string> = {
  evidence_not_found: "引用依据未通过核对",
  evidence_unsupported: "引用依据不足以支持这条结论",
  invalid_scope: "归属范围无效",
  invalid_arguments: "提交参数不合法",
  rejected_content: "这条内容你之前明确拒绝过",
  create_failed: "创建待审批条目失败",
};
const isKnowledgeProposalTool = computed(
  () =>
    (props.message.presentation?.tool || props.message.toolName || "") ===
    "propose_knowledge",
);
/**
 * 文件读取失败的可读事实（#12）：只认程序字段（toolCode / toolCategory /
 * toolFileRead），并给出真实原因与下一步；不是文件读取失败时是 null。
 */
const fileReadFailure = computed(() => fileReadFailureOf(props.message));
const toolFailureLine = computed(() => {
  if (!toolFailed.value) return "";
  if (fileReadFailure.value) return fileReadFailure.value.headline;
  if (isKnowledgeProposalTool.value) {
    const label = KNOWLEDGE_FAILURE_LABELS[String(props.message.toolCode ?? "")];
    return label ? `知识提交未成功，${label}` : "知识提交未成功";
  }
  const raw = (props.message.toolError ?? "").trim();
  if (raw) {
    if (raw.length <= FAILURE_LINE_LIMIT) return raw;
    return `${raw.slice(0, FAILURE_LINE_LIMIT)}…（展开可看完整原因）`;
  }
  if (toolState.value === "cancelled") return "这次执行已取消";
  if (toolState.value === "unknown") return "结果未收到";
  return "这次执行没有成功";
});

/** 独立任务的状态文案（用户看到的是「独立任务」，不是内部智能体进程） */
const SUBAGENT_LABELS: Record<string, string> = {
  queued: "开始",
  running: "进行中",
  done: "已完成",
  failed: "失败",
};
const subagentLabel = computed(
  () => SUBAGENT_LABELS[props.message.taskStatus ?? "running"] ?? "进行中",
);
const subagentRunning = computed(
  () => props.message.taskStatus === "queued" || props.message.taskStatus === "running",
);

/** 原始工具名：只用于悬停提示 / 排查，不作为界面标题（界面标题是中文展示名） */
const rawToolName = computed(
  () => props.message.presentation?.tool || props.message.toolName || "工具",
);

/** 呈现优先：summary 兜底原始内容预览 */
const toolSummary = computed(
  () => props.message.presentation?.summary || props.message.content || "",
);

/** 工具调用历史的全文（参数 + 输出）：展开时才去取，避免历史页一次带上几十万字 */
const toolArgsText = computed(() => props.message.toolArgs ?? "");
const toolRecordLoading = computed(() => props.message.toolRecordLoading === true);
const toolRecordError = computed(() => props.message.toolRecordError ?? "");
/** 库里没有输出正文时，说清是「没保存」还是「按保留期清掉了」 */
const toolMissingNote = computed(() => {
  if (!props.message.toolOutputMissing) return "";
  return props.message.toolMissingReason === "setting"
    ? "完整输出未保存（设置里关闭了「保存工具输出全文」）"
    : "完整输出已按保留设置清理";
});

/**
 * 展开卡片：首次展开时按记录 id 取全文（参数 + 输出）。
 *
 * 实时与历史两种卡片走同一条路径 —— 实时事件只带 200 字预览，
 * 历史预览 400 字，全文都只在库里。
 */
function toggleTool() {
  open.value = !open.value;
  if (!open.value) return;
  const m = props.message;
  if (!m.toolRecordId || m.toolRecordLoaded || m.toolRecordLoading) return;
  void session.loadToolRecord(m.id);
}

function formatTime(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

const topicLine = computed(() => {
  // 只展示话题名，不暴露内部话题 ID（此前 slice(-4) 会显示"话题 #5320"这类编号，
  // 用户误以为是回答内容）
  return props.message.topicName || session.topicName || "默认话题";
});

/** 单行 metadata：时间 +（仅开发者模式）本 turn token */
const metaText = computed(() => {
  const time = formatTime(props.message.createdAt);
  return tokText.value ? `${time} · ${tokText.value}` : time;
});

/**
 * 「后端已核对」那一行：只有这一轮真的核对过（模型调了 declare_completion 且
 * 后端逐条对上）才有。它是**事实说明**，不是装饰 —— 没有就不占位置。
 */
const verifiedText = computed(() => {
  const fact = props.message.verified;
  if (!fact) return "";
  return fact.basis ? `后端已核对：${fact.basis}` : "后端已核对";
});

/**
 * 系统核对注记（后端事实，不是模型的说法）：契约 §七 C1 要求它在**独立「系统事实」区域**
 * 渲染 —— 所以这里把正文与注记切开：正文照常走 Markdown（打字机只作用于正文），
 * 注记单独成块。同一段文字只出现一次（content 里本来就只存了一份）。
 */
const answerParts = computed(() => splitSystemAnnotation(props.message.content ?? ""));
const answerBody = computed(() => answerParts.value.body);
const systemNote = computed(() => answerParts.value.annotation);

/**
 * 用户消息上的附件行。
 *
 * 只展示**真实拿到的元数据**（名称 / 大小 / 保存方式 / 可用性 / 失败原因）；
 * 只有 id 没有元数据时如实说「元数据未加载」，绝不编造文件名或状态。
 */
const attachmentChips = computed(() => props.message.attachments ?? []);

/**
 * 「在右侧查看」：只读预览（C 的 store 通过 previewBridge 注册）。
 * 身份按契约 §4.3 用 attachment id（同名不同文件是两个标签），没有 version 时
 * 身份退化为 attachment:<id>；**不用文件名当身份**。未接线时不渲染按钮。
 */
const previewAvailable = hasConversationPreviewOpener();
/** 回复里的代码块 → 右侧只读预览（身份 replycode:<messageId>:<blockIndex>）。 */
const replyCodePreviewAvailable = hasConversationReplyCodeOpener();
interface CodeBlockRef {
  index: number;
  language: string;
  text: string;
}
const codeBlocks = computed<CodeBlockRef[]>(() => {
  if (props.message.role !== "assistant" || props.message.interim) return [];
  const source = String(props.message.content || "");
  const blocks: CodeBlockRef[] = [];
  const fence = /(?:^|\n)(`{3,}|~{3,})([^\n]*)\n([\s\S]*?)\n\1/g;
  let match: RegExpExecArray | null;
  let index = 0;
  while ((match = fence.exec(source)) !== null && blocks.length < 4) {
    blocks.push({ index, language: String(match[2] || "").trim(), text: match[3] });
    index += 1;
  }
  return blocks;
});
const replyCodeNotice = ref("");
function previewCodeBlock(block: CodeBlockRef): void {
  const ok = openConversationReplyCode({
    messageId: String(props.message.id || ""),
    blockIndex: block.index,
    text: block.text,
    language: block.language || undefined,
    // 标签本身会带上类别（「代码」）；这里只给语言，避免出现「ts 代码代码」。
    title: block.language || "回复中的代码",
  });
  // 成功不弹说明：右侧预览打开本身就是反馈；只在真的没接上时保留失败原因。
  replyCodeNotice.value = ok ? "" : "右侧预览还没有接上（不会打开空白面板）";
}
/**
 * 这个附件此刻**实际**能不能预览：可读状态 + 格式能力 + 当前上下文入口
 * （与 AttachmentChip 使用同一份共享事实，不在消息区另写一套）。
 */
function previewAvailabilityOf(attachment: MessageAttachment) {
  return attachmentPreviewAvailabilityOf(attachment, { entryAvailable: previewAvailable });
}
function canPreview(attachment: MessageAttachment): boolean {
  return previewAvailabilityOf(attachment).available;
}
function previewOne(attachment: MessageAttachment): void {
  if (!canPreview(attachment)) {
    // 入口事件即使误触发也不打开空白面板：把真实原因留在这一行。
    attachNotice.value = "这个附件现在不能预览：" + previewAvailabilityOf(attachment).reason;
    return;
  }
  const ok = openConversationPreview(
    previewTargetForAttachment({
      id: attachment.id,
      name: attachment.name,
      topicId: attachment.topicId ?? null,
      storedPath: attachment.storedPath ?? null,
      sourcePath: attachment.sourcePath ?? null,
    }),
  );
  // 成功由右侧预览面板自己反馈（读屏状态 + 激活标签高亮）；消息区不再追加成功文案。
  // 只有在真的没打开时才就地说明，绝不留一句「已在右侧打开」的旧提示。
  attachNotice.value = ok ? "" : "这个版本还没有接上右侧预览（不会打开空白面板）";
}

/**
 * 简短执行记录 → 左侧任务栏定位（A 的 store 通过 taskLocator 注册）。
 * 没有注册时不渲染按钮；定位失败会如实说明，不假装已经定位。
 */
const locateAvailable = hasExecutionTaskLocator();
const locateNotice = ref("");
const locateRef = computed(() => {
  if (props.message.role === "tool") {
    // 任务栏的工具执行身份**只能是** tool_records.id（不是 callId / 消息 id）。
    // 没有真实记录 id 时不显示按钮：宁可晚一步出现，也不给一个注定找不到的入口。
    const sourceId = String(props.message.toolRecordId ?? "").trim();
    return sourceId
      ? { source: "tool" as const, sourceId, turnId: props.message.turnId ?? null, title: toolTitle.value }
      : null;
  }
  if (props.message.role === "subagent") {
    const sourceId = props.message.taskId || props.message.id;
    return sourceId
      ? { source: "subagent" as const, sourceId, turnId: props.message.turnId ?? null, title: props.message.toolName ?? undefined }
      : null;
  }
  return null;
});
/**
 * 按钮显示条件：不是「有执行记录 ID」就显示，而是这条记录**真的在任务栏条目里**。
 * memory_search 等后端不会生成任务条目的调用因此没有按钮；执行记录本身仍可展开阅读。
 */
const canLocate = computed(
  () => locateAvailable && isExecutionTaskLocatable(locateRef.value),
);
/**
 * 定位请求序号：快速连续点击时，较早的查找即使晚返回也不能覆盖最后一次点击的提示。
 */
let locateRequestSeq = 0;
async function locateTask(): Promise<void> {
  const ref = locateRef.value;
  if (!ref) return;
  const seq = ++locateRequestSeq;
  // 新的一次点击先清掉上一次的成功/失败状态，避免旧提示留在卡面上。
  locateNotice.value = "";
  const result = await locateExecutionTask(ref);
  if (seq !== locateRequestSeq) return;
  // 成功以左侧条目高亮为反馈，不在消息卡再写一遍；失败只在这里说一处，
  // 文案由定位流程给出（列表不可用 / 未找到是两件不同的事）。
  locateNotice.value = result.ok ? "" : (result.message || "未找到对应任务");
}


// -- 多媒体附件的读取事实（契约 §4.4）：只显示已经发生的事 ------------------

/**
 * 媒体读取事实按**附件真实 ID**关联（契约 §4.4）：
 * * 对得上附件 id 的 → 挂到那一个 AttachmentChip 上（短状态在文件名旁，展开看原有事实）；
 * * 对不上（卡片 id / 缺 id 的旧记录）→ 留在下面的兼容详情里独立显示；
 * 绝不按重名文件猜归属，也绝不让两条同 ID 的附件互相串。
 */
const mediaFactsByAttachment = computed(() => {
  const known = new Set(attachmentChips.value.map((item) => String(item.id)));
  const map = new Map<string, MessageMediaFact[]>();
  for (const raw of props.message.mediaFacts ?? []) {
    const id = String(raw.id ?? "");
    if (!id || !known.has(id)) continue;
    const bucket = map.get(id) ?? [];
    bucket.push(raw);
    map.set(id, bucket);
  }
  return map;
});
function mediaFactsForAttachment(id: string): MessageMediaFact[] {
  return mediaFactsByAttachment.value.get(String(id)) ?? [];
}
/**
 * 「是否随本轮发送」这一真实回执：只有后端受理（拿到 turn_id / 已进入队列）才敢说已发送；
 * 还没有受理时不宣称（发送中 / 结果未知各自有既有提示）。
 */
const sentWithTurn = computed<boolean | null>(() => {
  const message = props.message;
  if (message.queued) return true;
  return message.turnId ? true : null;
});

/**
 * 兼容详情：对不上附件 ID 的旧记录事实（卡片 id / 缺 id）独立列出。
 *
 * 每一条都带**真实原因**与**时间位置**；五态词分开报告，
 * 只说「本次读到/没读到什么」，绝不把「已交付」说成「模型已理解」。
 */
const mediaFactRows = computed(() => {
  const known = new Set(attachmentChips.value.map((item) => String(item.id)));
  const list = (props.message.mediaFacts ?? []).filter((raw) => {
    const id = String(raw.id ?? "");
    return !id || !known.has(id);
  });
  return list.map((raw, index) => {
    const fact = mediaFactsOf({
      source: raw.source,
      reason: raw.reason,
      transcript: raw.transcript,
      range: raw.range ?? null,
      frames: raw.frames ?? null,
      engine: raw.engine ?? null,
      bytes: raw.bytes,
    });
    const id = String(raw.id ?? "");
    const attached = id ? attachmentChips.value.find((item) => item.id === id) : undefined;
    return {
      key: (id || "media") + "-" + index,
      name: attached?.name || String(raw.label ?? "") || "未命名媒体",
      fact,
      at: formatTime(raw.at),
    };
  });
});

// -- 附件行（契约 §1.6）：显示交给 AttachmentChip，动作接在这里 ----------

/** 正在处理的附件 id（打开 / 重新定位 / 重试共用）：防重复点击 */
const attachBusyId = ref<string | null>(null);
/** 附件操作的结果：失败必须留在这一行上，不能只写控制台 */
const attachNotice = ref("");

/** 就地更新一条附件（重新定位 / 重试会返回后端确认过的新状态） */
function applyAttachment(next: AttachmentRef) {
  const list = props.message.attachments;
  if (!list) return;
  const index = list.findIndex((a) => a.id === next.id);
  if (index >= 0) list[index] = next;
}

/**
 * 打开附件副本（契约 §1.6）：走附件服务（浏览器 fetch 副本 / 桌面原生打开），
 * **绝不接受任意路径**。服务还没提供这个入口时如实说明，不给一个假动作。
 */
async function openOne(id: string) {
  const ref = attachmentChips.value.find((a) => a.id === id);
  if (!ref || attachBusyId.value) return;
  attachBusyId.value = id;
  attachNotice.value = "";
  try {
    const mod = (await import("../services/attachments")) as unknown as {
      openAttachment?: (attachment: AttachmentRef) => Promise<void> | void;
    };
    if (typeof mod.openAttachment !== "function") {
      attachNotice.value = "这个版本还没有提供「打开副本」的入口（缺少附件内容接口）";
      return;
    }
    await mod.openAttachment(ref);
  } catch (e) {
    attachNotice.value = `打开没有成功：${(e as Error).message}（可以重试）`;
  } finally {
    attachBusyId.value = null;
  }
}

/**
 * 重新定位引用型附件（契约 §1.6）：原生选择器给新路径 → 后端重新校验
 * 大小 / 保存方式 / 状态；失败如实显示，仍可再试。
 */
async function relocateOne(id: string) {
  const ref = attachmentChips.value.find((a) => a.id === id);
  if (!ref || attachBusyId.value) return;
  attachBusyId.value = id;
  attachNotice.value = "";
  try {
    const path = await pickLocalPath();
    if (!path) return; // 用户取消：什么也没发生，不能假装成功
    const updated = await relocateAttachment(id, path);
    applyAttachment(updated);
    attachNotice.value = `已重新定位：${updated.name}`;
  } catch (e) {
    attachNotice.value = `重新定位没有成功：${(e as Error).message}（可以重试）`;
  } finally {
    attachBusyId.value = null;
  }
}

/**
 * 「重新上传」（契约 §1.4，浏览器字节上传）：QIO 手里没有内容、也没有原地址，
 * 只能由用户重新给一次文件。
 *
 * 结果归属（F04）：新附件进入**发起操作话题**的待发送附件列表（显示可使用入口并持久化），
 * 原历史记录与旧 turn 的附件归属**保持不变** —— 不只是在后端建一条记录 + 弹一句成功。
 */
async function reuploadOne(id: string) {
  const ref = attachmentChips.value.find((a) => a.id === id);
  if (!ref || attachBusyId.value) return;
  attachBusyId.value = id;
  attachNotice.value = "";
  // 发起话题：优先当前话题，退化才用附件自身记录的话题事实
  const topicId = session.currentTopicId ?? ref.topicId ?? null;
  try {
    let created: AttachmentRef | null = null;
    const path = await pickLocalPath();
    if (path) {
      created = await prepareAttachment(path, { topicId, name: ref.name });
    } else {
      const file = await pickBrowserFile();
      if (!file) return; // 用户取消：什么也没发生，不假装成功
      created = await uploadAttachment(file, { topicId });
    }
    if (!created) return;
    // 成功创建后立即进入发起话题的待发送列表（持久化 + 广播给 Composer）
    addPendingAttachment(topicId, created);
    attachNotice.value =
      `已重新上传并加入待发送附件：${created.name}；原来那条「${ref.name}」的历史记录保留（QIO 无法从原地址恢复）`;
    // 还在后台准备的：继续跟进，就绪后更新待发送列表里的同一条
    if (created.state === "prepared") {
      void waitUntilSettled(created)
        .then((settled) => addPendingAttachment(topicId, settled))
        .catch(() => {
          /* 状态没跟到：待发列表里的 chip 会显示准备中，不谎报成功 */
        });
    }
  } catch (e) {
    attachNotice.value = `重新上传没有成功：${(e as Error).message}（可以重试）`;
  } finally {
    attachBusyId.value = null;
  }
}

/** 失败 / 变化后重试同一行（不新建附件） */
async function retryOne(id: string) {
  if (attachBusyId.value) return;
  attachBusyId.value = id;
  attachNotice.value = "";
  try {
    const updated = await retryAttachment(id);
    applyAttachment(updated);
  } catch (e) {
    attachNotice.value = `重试没有成功：${(e as Error).message}`;
  } finally {
    attachBusyId.value = null;
  }
}

/**
 * 已发出消息上的「移除」：附件是这条消息的一部分，不能在这里抹掉。
 * 说清楚而不是让按钮看起来能点却没反应。
 */
function removeOne(id: string) {
  const ref = attachmentChips.value.find((a) => a.id === id);
  attachNotice.value = `这条消息已经发出：${ref?.name ?? "附件"} 是消息的一部分，不能在这里移除`;
}
</script>

<template>
  <div
    class="message"
    :class="[
      message.role,
      { fresh: isFresh, 'intent-record': intentExecution, 'program-record': !intentExecution && Boolean(programMessageKind) },
    ]"
    data-qio-fit
  >
    <!--
      消息宽度链根：data-qio-fit = min-width:0 + max-width:100% + overflow-x:clip。
      横向溢出的真正修复在下面的布局（min-width:0 / 换行 / 收缩），clip 只是边界保护。
    -->
    <!--
      意图执行记录（R2 契约 §四）：与「用户亲自输入的消息」明确区分。
      只渲染服务端结构化的 intent_execution 对象；record_head !== true 的记录在
      MessageStream 层已过滤，组件内也会拒绝渲染（双保险，历史/实时同一入口）。
    -->
    <template v-if="intentExecution">
      <IntentExecutionMessage :record="intentExecution" />
    </template>

    <!-- 程序生成的消息：绝不当用户消息渲染，只给固定标签 + 可读摘要（无任何内部编号/原文） -->
    <template v-else-if="programMessageKind">
      <InternalProgramMessage :kind="programMessageKind" />
    </template>

    <template v-else-if="message.role === 'user'">
      <div class="bubble user-bubble" data-qio-fit>
        <div class="plain">{{ message.content }}</div>
      </div>
      <!--
        卡片引用（R29 契约 §3.3）：只在**消息内容末尾**渲染，不进正文 Markdown、
        不占全局栏；普通对话与互动对话共用这一处（两边的消息流是同一个组件）。
      -->
      <div
        v-if="cardRefs.length"
        class="card-ref-row"
        data-qio-fit
        data-test="message-card-refs"
      >
        <CardReferenceChip
          v-for="reference in cardRefs"
          :key="reference.refId"
          :reference="reference"
          @open="emit('open-card-ref', $event)"
        />
      </div>
      <!--
        附件行（契约 §1.6）：显示与「打开 / 重新定位 / 重试 / ×」入口由 C 的
        AttachmentChip 负责，这里把事件接到真实动作，并把结果就地反馈。
      -->
      <div
        v-if="attachmentChips.length"
        class="attach-row"
        data-qio-fit
        data-test="message-attachments"
      >
        <span
          v-for="a in attachmentChips"
          :key="a.id"
          class="attach-item"
          data-test="message-attachment"
          :data-id="a.id"
          :data-kind="a.kind"
          :data-state="a.state"
        >
          <AttachmentChip
            :attachment="a"
            context="message"
            :busy="attachBusyId === a.id"
            :previewable="previewAvailable"
            :media-facts="mediaFactsForAttachment(a.id)"
            :sent-with-turn="sentWithTurn"
            @open="openOne"
            @relocate="relocateOne"
            @retry="retryOne"
            @reupload="reuploadOne"
            @remove="removeOne"
            @preview="previewOne(a)"
          />
        </span>
      </div>
      <!--
        多媒体附件的读取事实（契约 §4.4）：已交付 / 抽样 / 转写 / 未支持，
        各带**真实原因**与时间位置。这里只报告已经发生的事，不推断模型理解了什么。
      -->
      <div
        v-if="mediaFactRows.length"
        class="media-facts"
        data-qio-fit
        data-test="message-media-facts"
      >
        <!-- 旧记录 / 卡片 id / 元数据未加载：对不上附件记录的事实独立显示，按原样列出，不按文件名猜归属 -->
        <p class="media-facts-note" data-test="message-media-facts-note">
          这些读取事实对不上附件记录（卡片 ID / 旧记录 / 附件元数据未加载）：按原样列出，不按文件名猜归属。
        </p>
        <p
          v-for="row in mediaFactRows"
          :key="row.key"
          class="media-fact"
          :data-test="'media-fact'"
          :data-source="row.fact.source"
          :data-read="row.fact.read ? 'true' : 'false'"
        >
          <span class="media-fact-head">
            <span class="media-fact-name" data-test="media-fact-name">{{ row.name }}</span>
            <span class="media-fact-state" data-test="media-fact-label">{{ row.fact.label }}</span>
            <span v-if="row.at" class="media-fact-at mono" data-test="media-fact-at">{{ row.at }}</span>
          </span>
          <span class="media-fact-detail" data-test="media-fact-detail">{{ row.fact.detail }}</span>
          <span
            v-if="row.fact.transcript"
            class="media-fact-transcript"
            data-test="media-fact-transcript"
          >{{ row.fact.transcript }}</span>
        </p>
      </div>
      <!-- 受理回执与界面不一致：这条消息实际没带上附件（绝不假装带上了） -->
      <p
        v-if="message.attachmentNotice"
        class="attach-notice"
        role="status"
        data-qio-fit
        data-test="attachment-receipt-notice"
      >
        {{ message.attachmentNotice }}
      </p>
      <p v-if="attachNotice" class="attach-notice" role="status" data-qio-fit data-test="attachment-notice">
        {{ attachNotice }}
      </p>
      <p
        v-else-if="!attachmentChips.length && message.attachmentIds?.length"
        class="attach-note mono"
        data-qio-fit
      >
        带了 {{ message.attachmentIds.length }} 个附件（元数据未加载）
      </p>
      <div class="meta mono" data-qio-fit>
        <span v-if="message.queued" class="queued-tag">等待中</span>
        <span class="ts">{{ formatTime(message.createdAt) }}</span>
        <button v-if="!message.queued" class="copy-btn" type="button" :class="{ fail: copyState === 'fail' }" @click="copyContent">
          {{ copyLabel }}
        </button>
      </div>
    </template>

    <template v-else-if="message.role === 'tool'">
      <div
        class="tool-card qio-card"
        data-qio-fit
        :class="{ fail: toolFailed, running: toolRunning, awaiting: toolAwaitingApproval, open }"
        :data-state="
          toolRunning
            ? 'running'
            : toolFailed
              ? 'failed'
              : toolAwaitingApproval
                ? 'awaiting'
                : 'ready'
        "
        v-qio-tip="rawToolName"
      >
        <button
          class="tool-head"
          type="button"
          @click="toggleTool"
          :aria-expanded="open"
          v-qio-tip="open ? '收起' : '展开'"
        >
          <span
            class="tool-mark"
            :class="
              toolRunning
                ? 'running'
                : toolFailed
                  ? 'fail'
                  : toolAwaitingApproval
                    ? 'awaiting'
                    : 'ok'
            "
          >
            {{ toolMark }}
          </span>
          <span class="tool-name mono">{{ toolTitle }}</span>
          <span
            v-if="toolRunning || toolStateLabel"
            class="tool-status qio-state"
            :class="
              toolRunning
                ? 'running info'
                : toolFailed
                  ? 'fail err'
                  : toolAwaitingApproval
                    ? 'awaiting'
                    : 'ok'
            "
          >
            {{ toolStateLabel }}
          </span>
          <span class="tool-chev">{{ open ? "▾" : "▸" }}</span>
        </button>
        <!-- 执行记录 → 左侧任务栏定位（A/Lead 注册后才出现） -->
        <button
          v-if="canLocate"
          class="task-locate"
          type="button"
          v-qio-tip="'在左侧任务栏定位这条执行记录（已归档的会定位到历史）'"
          @click="locateTask"
        >
          在任务栏查看
        </button>
        <p v-if="locateNotice" class="task-locate-note" role="status">{{ locateNotice }}</p>
        <!-- 结论写在卡面上：失败不能只藏在折叠详情里 -->
        <p v-if="toolFailureLine" class="tool-fail-line" role="status" data-qio-fit>
          {{ toolFailureLine }}
        </p>
        <!--
          文件读取失败：真实原因与下一步来自后端 file_read 事实（不是 toolError 原文）。
          具体工具名 / attachment_id / code / category / diagnostic 在展开后的诊断区。
        -->
        <div
          v-if="fileReadFailure"
          class="tool-fail-detail"
          data-qio-fit
          data-test="file-read-failure-detail"
        >
          <p v-if="fileReadFailure.reason" class="fr-reason">{{ fileReadFailure.reason }}</p>
          <p v-if="fileReadFailure.nextStep" class="fr-next">{{ fileReadFailure.nextStep }}</p>
        </div>
        <!-- 展开/收起必须连续：用 0fr→1fr 网格行做真实高度过渡，
             不再 v-show 瞬切（detail-wrap 不设内边距，否则收起时会留下细条） -->
        <div class="tool-detail-wrap" :class="{ open }">
          <div class="tool-detail-clip">
            <div class="tool-detail" data-qio-fit>
              <!-- 06/10：调用时间与耗时只在展开后出现；收起态保持短卡片。 -->
              <p v-if="open" class="tool-detail-meta mono" data-test="tool-detail-meta">
                <span>调用时间 {{ formatTime(message.createdAt) || "未记录" }}</span>
                <span v-if="durationText">耗时 {{ durationText }}</span>
              </p>
              <!-- 参数与输出分开：参数是「它想做什么」，输出是「结果是什么」 -->
              <div v-if="toolArgsText" class="tool-detail-sec" data-qio-fit>
                <div class="sec-label mono">参数</div>
                <pre data-qio-fit>{{ toolArgsText }}</pre>
              </div>
              <div class="tool-detail-sec" data-qio-fit>
                <div class="sec-label mono">输出</div>
                <pre data-qio-fit>{{ toolSummary }}</pre>
              </div>
              <p v-if="toolRecordLoading" class="tool-note mono" role="status" data-qio-fit>
                正在读取完整输出…
              </p>
              <p v-else-if="toolRecordError" class="tool-note err" role="status" data-qio-fit>
                {{ toolRecordError }}
                <button class="link" type="button" @click="session.loadToolRecord(message.id)">
                  重试
                </button>
              </p>
              <p v-else-if="toolMissingNote" class="tool-note mono" role="status" data-qio-fit>
                {{ toolMissingNote }}
              </p>
              <p v-else-if="message.toolTruncated" class="tool-note mono" role="status" data-qio-fit>
                输出过长，已截断（单条上限 4 万字）
              </p>
              <!--
                文件读取失败：原始 toolError 里可能是给模型的内部指令
                （「可以让用户…」「可以先不传…」），不作为可见文案；这里只显示结构化诊断。
              -->
              <div
                v-if="fileReadFailure"
                class="tool-detail-sec"
                data-qio-fit
                data-test="tool-file-read-diagnostics"
              >
                <div class="sec-label mono">诊断</div>
                <dl class="fr-diag">
                  <template v-for="row in fileReadFailure.rows" :key="row.label">
                    <dt class="mono">{{ row.label }}</dt>
                    <dd class="mono">{{ row.value }}</dd>
                  </template>
                </dl>
              </div>
              <p
                v-else-if="message.toolError"
                class="tool-error"
                data-qio-fit
              >{{ message.toolError }}</p>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- 独立任务：与「普通工具」明确区分（spec 第 61~65 条） -->
    <template v-else-if="message.role === 'subagent'">
      <div
        class="subagent-card qio-card"
        data-qio-fit
        :class="{ fail: message.taskStatus === 'failed' }"
        :data-state="subagentRunning ? 'running' : message.taskStatus === 'failed' ? 'failed' : 'ready'"
      >
        <div class="sub-head">
          <span class="sub-kind qio-tag">独立任务</span>
          <span class="sub-name serif">{{ message.toolName || "未命名任务" }}</span>
          <span
            class="sub-state qio-state"
            :class="subagentRunning ? 'running info' : message.taskStatus === 'failed' ? 'err' : 'ok'"
          >{{ subagentLabel }}</span>
        </div>
        <button
          v-if="canLocate"
          class="task-locate"
          type="button"
          v-qio-tip="'在左侧任务栏定位这项独立任务'"
          @click="locateTask"
        >
          在任务栏查看
        </button>
        <p v-if="locateNotice" class="task-locate-note" role="status">{{ locateNotice }}</p>
        <p class="sub-line">
          QIO 正在单独处理这项任务{{ subagentRunning ? "" : "（已完成）" }}
        </p>
        <p v-if="message.taskGoal" class="sub-goal" data-qio-fit>目标：{{ message.taskGoal }}</p>
        <p v-if="!subagentRunning && message.content" class="sub-result" data-qio-fit>
          {{ message.content }}
        </p>
        <p v-if="message.taskStatus === 'failed'" class="sub-fail" role="status" data-qio-fit>
          这项独立任务没有完成：{{ message.toolError || "展开后可让 QIO 继续处理" }}
        </p>
      </div>
    </template>

    <!-- 工具创建：一条流程一张卡，原地推进 -->
    <template v-else-if="message.role === 'tool_creation'">
      <ToolCreationCard :message="message" />
    </template>

    <!--
      中间话（interim）**不是气泡**：它是过程说明，统一由过程区（TurnProcess）渲染。
      这里保留同一条渲染路径，所以整段文字在 DOM 里只出现一次。
    -->
    <template v-else-if="message.role === 'assistant' && message.interim">
      <p class="process-line" data-qio-fit data-test="process-line">{{ message.content }}</p>
    </template>

    <template v-else>
      <!-- 流式生成中的正文不逐字播报给辅助阅读工具（aria-busy + 不设 live 区域），
           落定后由正常文档流阅读即可。 -->
      <div
        class="bubble assist-bubble"
        data-qio-fit
        :aria-busy="message.streaming ? 'true' : undefined"
        :aria-live="message.streaming ? 'off' : undefined"
      >
        <div v-if="showTopic" class="tname serif">{{ topicLine }}</div>
        <!--
          打字机只用于「一次整段到达」的文本（旧后端整段推送）。
          已经被增量更新过的消息（assistantGrew）必须立刻显示收到的全文：
          增量本身就是节奏，再叠一层逐字点亮就等于让用户看不到已经到达的回答。
        -->
        <MarkdownContent
          :source="answerBody"
          :reveal="!!message.streaming && !message.assistantGrew"
          :cps="ui.typewriterCps"
          :pace-ms="message.paceMs ?? null"
          :streaming="!!message.streaming && message.interim !== true"
        />
        <p v-if="verifiedText" class="verified-note mono" role="note" data-qio-fit>
          {{ verifiedText }}
        </p>
        <div
          v-if="codeBlocks.length && replyCodePreviewAvailable"
          class="code-preview-row"
          data-qio-fit
          data-test="reply-code-preview"
        >
          <button
            v-for="block in codeBlocks"
            :key="block.index"
            class="code-preview-btn"
            type="button"
            :aria-label="'在右侧查看这段' + (block.language || '') + '代码（只读）'"
            v-qio-tip="'在右侧只读预览这段' + (block.language || '') + '代码'"
            @click="previewCodeBlock(block)"
          >
            <span class="code-preview-glyph" aria-hidden="true">
              <svg viewBox="0 0 24 24">
                <path d="M8 6l-5 6 5 6M16 6l5 6-5 6" />
              </svg>
            </span>
            <span class="code-preview-lang mono">{{ block.language || "代码" }}</span>
            <span class="code-preview-eye" aria-hidden="true">
              <svg viewBox="0 0 24 24">
                <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z" />
                <circle cx="12" cy="12" r="3" />
              </svg>
            </span>
          </button>
        </div>
        <p v-if="replyCodeNotice" class="code-preview-notice" role="status" data-qio-fit>
          {{ replyCodeNotice }}
        </p>
      </div>
      <!-- 回答末尾的卡片引用：与用户消息同一条渲染路径（只在内容末尾，不在正文里） -->
      <div
        v-if="cardRefs.length"
        class="card-ref-row"
        data-qio-fit
        data-test="message-card-refs"
      >
        <CardReferenceChip
          v-for="reference in cardRefs"
          :key="reference.refId"
          :reference="reference"
          @open="emit('open-card-ref', $event)"
        />
      </div>
      <!--
        系统核对注记 = 后端事实，独立成块（不进正文 Markdown）：
        正文与注记各出现一次，也不参与打字机动画（它是在回答落定之后才到的）。
      -->
      <div
        v-if="systemNote"
        class="system-fact"
        data-qio-fit
        data-test="answer-system-note"
        role="note"
      >
        <span class="sf-kind mono">系统事实</span>
        <p class="sf-body">{{ systemNote }}</p>
      </div>
      <div class="meta mono" data-qio-fit>
        <span class="ts">{{ metaText }}</span>
        <button class="copy-btn" type="button" :class="{ fail: copyState === 'fail' }" @click="copyContent">
          {{ copyLabel }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
/* ==========================================================================
   宽度链（对话不得横向滚动）
   真正的修复在布局：每一层都 min-width: 0 让 flex 子项可以收缩、长文本换行、
   按钮空间不足时换行重排；data-qio-fit（overflow-x: clip）只是边界保护。
   ========================================================================== */
.message,
.bubble,
.attach-row,
.media-facts,
.system-fact,
.process-line,
.attach-notice,
.attach-note,
.meta {
  min-width: 0;
}
/* 图片 / 视频 / 画布按消息可用宽度等比适配（只改呈现，不改数据、不裁切） */
.message :where(img, video, canvas) {
  max-width: 100%;
  height: auto;
}
/* 附件名 / 超长路径 / 连续字符：视觉换行，不改字符序列 */
.attach-row .attach-item {
  min-width: 0;
}
.system-fact .sf-body,
.process-line,
.attach-notice,
.attach-note,
.sub-result,
.sub-goal,
.tool-error,
.tool-note,
.tool-fail-line,
.sub-fail {
  overflow-wrap: anywhere;
}
.media-facts {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  margin: var(--sp-1) 0 0;
  padding-left: var(--sp-2);
  border-left: 2px solid var(--border-subtle);
}
.media-facts-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.media-fact {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
}
.media-fact-head {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  flex-wrap: wrap;
}
.media-fact-name {
  color: var(--text-primary);
}
.media-fact-state {
  color: var(--text-muted);
}
.media-fact-at,
.media-fact-transcript {
  font-family: var(--mono);
  font-size: var(--fs-tech);
  color: var(--text-muted);
}
.media-fact-transcript {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--text-primary);
}

.message {
  display: flex;
  flex-direction: column;
  /* 左半边完整显示：比原 640px 更宽，宽屏下消息占左侧更充分 */
  max-width: min(760px, 100%);
  /* 收缩到可用宽度：内容再宽也不许把消息列撑出去 */
  min-width: 0;
  margin: 6px 0;
  font-size: 14.5px;
  line-height: 1.75;
}
/* 本次会话新产生的消息最多一次很短的入场；历史消息没有这个类，不会重播 */
.message.fresh {
  animation: msg-in var(--dur-menu) var(--ease-out) both;
}
@keyframes msg-in {
  from { opacity: 0; transform: translateY(3px); }
  to { opacity: 1; transform: none; }
}
.message.user {
  margin-left: auto;
  align-items: flex-end;
  /* 用户消息收窄：靠 alignment + 字色区分角色，不用整块色填充 */
  max-width: min(620px, 88%);
}
/* 意图执行记录：左侧整宽记录卡（不是用户消息），不继承用户侧的右对齐与玫红规线 */
.message.intent-record {
  margin-left: 0;
  margin-right: auto;
  align-items: stretch;
  max-width: min(760px, 100%);
}
/* 程序生成的消息（续作 / 板面提交）：左侧整宽记录条，不继承用户侧的右对齐与玫红规线 */
.message.program-record {
  margin-left: 0;
  margin-right: auto;
  align-items: stretch;
  max-width: min(760px, 100%);
}
.message.assistant {
  margin-right: auto;
  align-items: flex-start;
}
/* 系统核对注记：独立「系统事实」区域（契约 §七 C1），与正文明确分开 */
.system-fact {
  margin: 6px 0 0;
  padding: 6px 10px;
  max-width: min(760px, 100%);
  border-left: 2px solid var(--border-strong);
  background: var(--bg-inset);
  border-radius: var(--qio-ui-radius);
}
.sf-kind {
  display: block;
  font-size: 10.5px;
  letter-spacing: 0.06em;
  color: var(--text-faint);
}
.sf-body {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--text-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
/* 「后端已核对」：贴在回答内部的一行事实，克制、不抢正文 */
.verified-note {
  margin: 8px 0 0;
  padding-left: 8px;
  border-left: 2px solid var(--border-strong);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.bubble {
  padding: 10px 16px;
}
/* 用户侧：无底色，右侧玫红细规线 + 右对齐位置 —— editorial 对话而非 IM 气泡 */
.user-bubble {
  background: transparent;
  color: var(--text-strong);
  border-right: 2px solid var(--accent);
  border-radius: 0;
  padding: 2px 14px 2px 16px;
  text-align: left;
}
.user-bubble .plain {
  white-space: pre-wrap;
  /* 用户消息是**纯文本**通道（不经过 markdown），长 URL / 路径 / 连续字符必须自己换行：
     气泡带 data-qio-fit（overflow-x: clip），不换行就等于「文字被裁掉且滚不动」——
     复核实测 clientW 588 / scrollW 2251（422 字符 URL 渲染宽度 3152px）。 */
  overflow-wrap: anywhere;
  word-break: break-word;
}
.assist-bubble {
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: 14px 14px 14px 4px;
}
.tname {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-strong);
  margin-bottom: 6px;
}
/* 过程说明行：安静的一行文字，不是气泡（interim 不再单独成气泡） */
.process-line {
  margin: 1px 0 1px 6px;
  padding-left: 10px;
  border-left: 1px solid var(--border-subtle);
  max-width: min(760px, 100%);
  font-family: var(--sans);
  font-size: var(--fs-sm);
  line-height: 1.75;
  color: var(--text-secondary);
  white-space: pre-wrap;
}
/* 附件行：用户消息下方的一排小签，数据用等宽字体 */
.attach-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: flex-end;
  margin-top: 4px;
  max-width: min(620px, 100%);
}
.attach-item {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
}
/*
  卡片引用行：消息内容末尾的一排胶囊。左对齐贴正文起始边，
  与附件行（右对齐）区分：附件属于这条消息，引用属于正文里讨论的对象。
*/
.card-ref-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin-top: 6px;
  max-width: 100%;
  min-width: 0;
}
/* 附件操作的结果（打开 / 重新定位 / 重试）：留住，不静默 */
.attach-notice {
  margin: 4px 0 0;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  text-align: right;
  max-width: min(620px, 100%);
  overflow-wrap: anywhere;
}
.attach-note {
  margin: 4px 0 0;
  font-size: 10.5px;
  color: var(--text-muted);
  text-align: right;
}
/* 元数据：默认就必须清楚可读（时间/用量属于信息，不是装饰）。
   统一用 --fs-meta 令牌（visual 负责在 tokens.css 定义；这里带 --fs-tech 兜底），
   颜色用实测 5.4:1 的 --text-muted，静态不透明；hover 只做轻微提亮。 */
.meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 6px;
  font-size: var(--fs-meta, var(--fs-tech));
  color: var(--text-muted);
  letter-spacing: 0.05em;
  opacity: 1;
  transition: color var(--dur-fast) var(--ease);
}
.message:hover .meta,
.message:focus-within .meta {
  color: var(--text-secondary);
}
.ts {
  color: var(--text-muted);
}
.queued-tag {
  color: var(--text-secondary);
  border: 1px solid var(--border-strong);
  border-radius: var(--r-pill);
  padding: 0 8px;
  letter-spacing: 0.06em;
}
.copy-btn {
  border: none;
  background: none;
  padding: 0 2px;
  font: inherit;
  color: var(--text-muted);
  cursor: pointer;
  opacity: 0;
  transition: opacity var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}
.message:hover .copy-btn,
.copy-btn:focus-visible {
  opacity: 1;
}
/* 触屏没有 hover：复制入口必须默认可见 */
@media (hover: none) {
  .copy-btn { opacity: 1; }
}
.copy-btn:hover {
  color: var(--accent);
}
.copy-btn.fail {
  color: var(--danger);
  opacity: 1;
}
.copy-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
  border-radius: var(--qio-ui-radius);
}
/* ---- 工具卡 ---- */
/* 卡片家族共用契约：`.qio-card`（底/边/圆角/层级）+ `data-state`（running/waiting/ready/failed）。
   工具卡是紧凑行式卡片，所以在这里覆盖内边距并把圆角对齐到家族值。 */
.tool-card {
  /* 06/10：收起态按「工具名 + 状态 + 操作」所需宽度显示，不铺满消息列；
     展开后才用整列宽度承载结果与调用时间。长内容仍在卡片内换行。 */
  width: fit-content;
  max-width: 100%;
  margin: 4px 0;
  padding: 0;
  border-radius: var(--qio-ui-radius);
  /* 纯裁剪（圆角 + 收起详情）：overflow: clip 不建立滚动容器 ——
     程序性滚动也做不到，不存在「看不见但能左右滚」的路径。 */
  overflow: clip;
  font-size: 12.5px;
}
.tool-card.open {
  width: 100%;
}
.tool-card.fail {
  border-color: var(--border-danger);
}
/* 运行中的卡不抢注意力：只用细边框 + 文字表达「还在跑」 */
.tool-card.running {
  border-style: dashed;
}
/* 等待审批：调用成功但尚未生效 —— 用警示色区分「已完成」 */
.tool-card.awaiting {
  border-color: var(--warning);
  border-style: dashed;
}
.tool-head {
  display: flex;
  align-items: center;
  /* 空间不足时（窄窗口 / 长工具名）操作信息换行重排，而不是把卡片撑宽 */
  flex-wrap: wrap;
  row-gap: 4px;
  gap: 10px;
  width: auto;
  max-width: 100%;
  min-width: 0;
  padding: 8px 12px;
  background: transparent;
  border: none;
  cursor: pointer;
  text-align: left;
  font-size: 11px;
  color: var(--text-secondary);
}
.tool-head:hover {
  background: var(--layer-hover);
}
.tool-mark {
  font-size: 12px;
}
.tool-mark.ok {
  color: var(--success);
}
.tool-mark.fail {
  color: var(--danger);
}
.tool-mark.running {
  color: var(--link);
}
.tool-mark.awaiting {
  color: var(--warning);
}
.tool-name {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--text-strong);
  letter-spacing: 0.02em;
}
.tool-status {
  padding: 1px 8px;
  border-radius: var(--qio-ui-radius);
  font-family: var(--mono);
  font-size: 10px;
  letter-spacing: 0.04em;
  border: 1px solid currentColor;
}
.tool-status.ok {
  color: var(--success);
}
.tool-status.fail {
  color: var(--danger);
}
.tool-status.running {
  color: var(--link);
}
.tool-status.awaiting {
  color: var(--warning);
}
/* 展开后的调用事实：与标题 / 按钮同一左对齐线，水平内边距一致。 */
.tool-detail-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin: 0 0 8px;
  padding: 0;
  font-size: 10.5px;
  color: var(--text-secondary);
  letter-spacing: 0.04em;
}
.tool-fail-line {
  margin: 0;
  padding: 0 12px 8px;
  color: var(--danger);
  font-size: 12px;
  /* 失败原因可能是一整条路径（没有空格可断行）：必须允许任意位置折行，
    否则窄窗口下会把卡片撑出横向溢出。 */
  overflow-wrap: anywhere;
}
/* 文件读取失败：原因 / 下一步接在结论下面，与结论同属卡面（详情仍在折叠区） */
.tool-fail-detail {
  margin: 0;
  padding: 0 12px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.tool-fail-detail .fr-reason,
.tool-fail-detail .fr-next {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.tool-fail-detail .fr-reason {
  color: var(--text-secondary);
}
.tool-fail-detail .fr-next {
  color: var(--text-muted);
}
/* 展开后的结构化诊断：标签 + 值两列，值可折行 */
.fr-diag {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 2px 10px;
  margin: 4px 0 0;
}
.fr-diag dt {
  margin: 0;
  color: var(--text-muted);
  font-size: 11px;
  letter-spacing: 0.04em;
}
.fr-diag dd {
  margin: 0;
  color: var(--text-secondary);
  font-size: 11px;
  overflow-wrap: anywhere;
}
.tool-detail-sec + .tool-detail-sec {
  margin-top: 8px;
}
.sec-label {
  font-size: 11px;
  color: var(--text-muted);
  letter-spacing: 0.08em;
}
.tool-note {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.tool-note.err {
  color: var(--danger);
}
.tool-time {
  margin-left: auto;
  color: var(--text-muted);
  letter-spacing: 0.05em;
}
.tool-chev {
  color: var(--text-muted);
  flex-shrink: 0;
  transition: transform var(--mo-1-state) var(--ease-1);
}
.tool-card.open .tool-head {
  width: 100%;
}
.tool-card.open .tool-chev { transform: rotate(90deg); }
/* 展开/收起：真实高度过渡（0fr → 1fr），收起后不占位、不拦截点击 */
.tool-detail-wrap {
  display: grid;
  grid-template-rows: 0fr;
  width: 100%;
  min-width: 0;
  /* 收起态不参与卡片的「短宽度」计算：长结果在展开后才占满消息列。 */
  contain: inline-size;
  transition: grid-template-rows var(--mo-2-in) var(--ease-2);
}
.tool-detail-wrap.open { grid-template-rows: 1fr; }
.tool-detail-clip {
  /* 展开/收起的高度过渡需要裁掉超出部分：纯裁剪 → overflow: clip，
     不建立任何可程序性滚动的容器（0fr→1fr 过渡照旧）。 */
  overflow: clip;
  min-height: 0;
  opacity: 0;
  transition: opacity var(--mo-2-in) var(--ease-2);
}
.tool-detail-wrap.open .tool-detail-clip { opacity: 1; }
.tool-detail {
  border-top: 1px solid var(--border-subtle);
  padding: 10px 12px;
  background: var(--bg-inset);
}
.tool-detail pre {
  font-size: 11px;
  /* 软换行：保留原始换行与缩进，长路径 / 长参数在视觉上折行（不改内容） */
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  color: var(--text-secondary);
  margin: 0;
  font-family: var(--mono);
}
.tool-error {
  color: var(--danger);
  font-size: 12px;
  margin: 4px 0 0;
  overflow-wrap: anywhere;
}
/* ---- 独立任务卡 ---- */
.subagent-card {
  margin: 4px 0;
  border-left: 2px solid var(--link);
  border-radius: var(--qio-ui-radius);
  padding: 10px 12px;
  font-size: 12.5px;
}
.subagent-card.fail {
  border-color: var(--border-danger);
  border-left-color: var(--danger);
}
.sub-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  row-gap: 4px;
  gap: 10px;
  min-width: 0;
}
.sub-kind {
  font-family: var(--mono);
  font-size: 10px;
  letter-spacing: 0.06em;
  color: var(--text-muted);
  border: 1px solid var(--border-strong);
  border-radius: var(--r-pill);
  padding: 0 8px;
}
.sub-name {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--text-strong);
  font-size: 14px;
}
.sub-state {
  margin-left: auto;
  font-size: 11px;
  color: var(--text-secondary);
}
.sub-state.running {
  color: var(--link);
}
.sub-line,
.sub-goal,
.sub-result,
.sub-fail {
  margin: 6px 0 0;
  color: var(--text-secondary);
  line-height: 1.6;
}
.sub-result {
  color: var(--text-primary);
  white-space: pre-wrap;
}
.sub-fail {
  color: var(--danger);
}

/* ---- 执行记录定位 / 右侧只读预览：安静的次要动作，不抢卡片主体 ---- */
.task-locate,
.preview-open {
  align-self: flex-start;
  margin-top: 6px;
  padding: 2px 9px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: transparent;
  color: var(--text-muted);
  font-family: var(--sans);
  font-size: 11px;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease-1), border-color var(--dur-fast) var(--ease-1);
}
.task-locate:hover,
.preview-open:hover {
  color: var(--link);
  border-color: var(--link);
}
.task-locate:focus-visible,
.preview-open:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.task-locate-note {
  margin: 4px 0 0;
  color: var(--text-muted);
  font-size: 11px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
/* 工具卡片没有外层内边距：按钮 / 反馈与标题共用 12px 左对齐线。 */
.tool-card > .task-locate {
  margin: 6px 12px 0;
}
.tool-card > .task-locate-note {
  margin: 4px 12px 8px;
}
.preview-open {
  flex: none;
}
.code-preview-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
/* 代码块预览：单胶囊 + 代码符号 + 语言 + 眼睛；不再用「在右侧查看…」文字药丸 */
.code-preview-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 32px;
  padding: 3px 5px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}
.code-preview-btn:hover {
  border-color: var(--accent);
  color: var(--text-strong);
}
.code-preview-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}
.code-preview-glyph {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--link);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
}
.code-preview-glyph svg {
  width: 13px;
  height: 13px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.code-preview-lang {
  font-size: 10.5px;
  color: var(--text-muted);
  white-space: nowrap;
}
.code-preview-eye {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  flex: none;
  transition: color var(--dur-fast) var(--ease), background-color var(--dur-fast) var(--ease);
}
.code-preview-btn:hover .code-preview-eye {
  color: var(--accent);
  background: var(--layer-hover);
}
.code-preview-eye svg {
  width: 14px;
  height: 14px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.code-preview-notice {
  margin: 4px 0 0;
  color: var(--text-muted);
  font-size: 11px;
  overflow-wrap: anywhere;
}
</style>