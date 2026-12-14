/**
 * 统一提问（ask_user）的共享状态 —— 契约 §8 冻结（2026-12-12）。
 *
 * 这里是「待答门禁」的唯一前端来源：
 * - `sendBlockedReason` 只要还有 waiting 组就不为 null；Composer / 互动提交区 / 直接重发
 *   都读同一个值，不许各自判断；
 * - `collapse()` 只改前端（`dismissedGroupId`），事件重放 / 刷新 / 重连不会把用户
 *   刚刚收起的弹窗反复弹开；只有「提交成功」或「不回答」才解除服务端 waiting；
 * - 草稿按 `groupId -> questionId` 保存：收起、切页、切话题都不丢；
 * - 请求标识稳定：双击 / 重试复用同一个 requestId，成功或换组后才换新的。
 *
 * 事件只是「去刷新」的信号，读取入口收敛在 events store 的 QUESTIONS_CHANGED 分发处
 * （恢复期由 restore 在有效快照 + 按序重放后补读被缓冲淘汰的变化；启动与重连由 App 补读），
 * 状态永远以 `GET /api/questions/pending` 的返回为准。
 */
import { computed, ref, type Ref } from "vue";
import { defineStore } from "pinia";
import {
  declineQuestionGroup,
  fetchPendingQuestions,
  looksLikeProtocolText,
  questionApiError,
  retryQuestionContinuation,
  submitQuestionAnswers,
  type QuestionAnswerErrorView,
  type QuestionAnswerInput,
  type QuestionGroupView,
} from "../services/questions";

/** 一道题的草稿：填空是字符串；单选目前是单个 optionId（保留数组形态给未来多选）。 */
export type QuestionDraftValue = string | string[];

export type QuestionsSubmitState = "idle" | "submitting" | "failed" | "saved" | "retrying";

/** 未回答时全局唯一的拦截原因（契约 §5 门禁文案口径）。 */
export const QUESTIONS_BLOCK_REASON =
  "有一组问题等待回答：提交回答或明确不回答后才能继续。";

/** 当前页面类型：自动打开只在来源匹配的页面发生。 */
export type QuestionsPage = "conversation" | "interactive";

/** 稳定的请求标识：crypto.randomUUID 可用就用，否则时间戳 + 随机后缀。 */
export function createQuestionRequestId(): string {
  const cryptoObject = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoObject && typeof cryptoObject.randomUUID === "function") {
    try {
      return cryptoObject.randomUUID();
    } catch {
      /* 某些受限环境会抛：退回到下面的兜底 */
    }
  }
  return `q${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function groupIdOf(group: QuestionGroupView | null | undefined): string {
  return String(group?.questionGroupId ?? "").trim();
}

function isWaiting(group: QuestionGroupView | null | undefined): boolean {
  return Boolean(group && group.state === "waiting");
}

/** 续作是否真的开始：ok 缺失的旧响应只认 state=started（不猜成功）。 */
function continuationStarted(continuation: { ok?: boolean; state?: string } | null | undefined): boolean {
  if (!continuation) return false;
  if (continuation.ok === true) return true;
  return continuation.ok === undefined && continuation.state === "started";
}

/**
 * 把一次失败翻译成**用户能读**的一句话。
 *
 * 纪律（#13）：弹窗里不出现接口路径、HTTP 状态码和 JSON —— `questionApiError`
 * 已经保证 `message` / `reason` 只来自结构化响应里的用户字段；这里再按
 * 「网络没响应 / 服务端暂时失败」给出受控文案，最后才用调用方兜底。
 */
function readableError(error: unknown, fallback: string): string {
  const parsed = questionApiError(error);
  if (parsed.status === 0 && !parsed.structured) {
    // 网络层 / 超时：给出受控结论；底层错误只有可读、非接口排障文本时才作为括号说明。
    const generic = error instanceof Error ? String(error.message || "").trim() : "";
    const detail =
      generic && !looksLikeProtocolText(generic) && !generic.includes("/api/")
        ? generic
        : "";
    return detail
      ? `网络没有响应（${detail}）。请检查连接后再试。`
      : "网络没有响应。请检查连接后再试。";
  }
  if (parsed.status >= 500) {
    return "服务暂时没有响应，请稍后再试。";
  }
  if (parsed.reason && !looksLikeProtocolText(parsed.reason)) return parsed.reason;
  if (parsed.message && !looksLikeProtocolText(parsed.message)) return parsed.message;
  return fallback;
}

/** 服务端逐题错误码 → 受控提示（message 不可用 / 是排障文本时才用）。 */
const QUESTION_CODE_TEXT: Readonly<Record<string, string>> = {
  answer_missing: "这一题还没有填写。",
  answer_empty: "这一题还没有填写。",
  answer_too_long: "这一题的回答太长了，请精简后重试。",
  option_required: "这一题还没有选择。",
  option_multiple: "这一题只能选择一个选项。",
  option_unknown: "这一题的选项无效，请重新选择。",
  question_unknown: "这一题的答案对不上原题，请重新填写。",
  answer_duplicate: "这一题只能给一个答案。",
};

/** 一道题在题下的提示：优先服务端用户文案，否则按 code 的受控文案。 */
function questionErrorText(item: QuestionAnswerErrorView): string {
  const message = String(item.message || "").trim();
  if (message && !looksLikeProtocolText(message)) return message;
  return QUESTION_CODE_TEXT[item.code] || "这一题的回答没有通过校验，请检查后重试。";
}

export const useQuestionsStore = defineStore("questions", () => {
  /* ---------------------------------------------------------------- state */

  /** 服务端 public 组：只有 waiting 才算门禁；保存答案后可能短暂保留为 answered。 */
  const pending = ref<QuestionGroupView | null>(null);
  /** 可重试续作的组（answered + continuation none/failed）：刷新后仍给「重试」入口。 */
  const retryable = ref<QuestionGroupView | null>(null);
  const revision = ref(0);
  /** 前端弹窗是否展开（collapse 只改它）。 */
  const expanded = ref(false);
  /** 与 expanded 互补的显式状态（契约 §8 列出的字段）。 */
  const collapsed = ref(true);
  /** 按 groupId -> questionId 保存的草稿；换组不清，收起不丢。 */
  const drafts = ref<Record<string, Record<string, QuestionDraftValue>>>({});
  const submitState = ref<QuestionsSubmitState>("idle");
  /** 逐题错误（questionId -> 可读原因）；组级原因放 lastError。 */
  const errors = ref<Record<string, string>>({});
  /**
   * 每次「逐题校验失败」递增的定位信号。
   *
   * 弹窗只监听这个数：错误集合变化（用户改输入会清掉一条）不该反复抢焦点，
   * 一次提交失败只把焦点/视野送到第一条错误。
   */
  const errorFocusToken = ref(0);
  /** 最近一次失败 / 提示（组级）；null = 没有要说的。 */
  const lastError = ref<string | null>(null);
  /** 用户主动收起的那一组：事件重放与刷新都不得自动重开它。 */
  const dismissedGroupId = ref("");
  /** 正在读服务端待答（单飞；期间再来的 refresh 只排一次补拉）。 */
  const refreshing = ref(false);
  /**
   * 待答权威读取的**只增序号**：每**真正**发起一次 GET /api/questions/pending 之前 +1。
   *
   * 为什么不能只看 refreshing 的上升沿：一次 refresh() 的 do/while 链里可能真的读多次
   * （等待期间又来 refresh 请求 → refreshAgain），refreshing 全程为 true，上升沿只记一次。
   * 恢复协议要按「读取开始顺序」判断丢失 / 变化是否已被覆盖，所以每次真实读取各记一次。
   * 命中在飞的 refreshInFlight（只设置 refreshAgain）不计数 —— 那一次没有发起读取。
   * 只增：resetForTest 也不清零，序号一旦被当作基线就不能回退。
   */
  const readSeqCounter = ref(0);
  /** 三个写操作的稳定幂等键：按组保存，成功 / 换组才换新。 */
  const answerRequestId = ref("");
  const answerRequestGroupId = ref("");
  const continuationRequestId = ref("");
  const continuationRequestGroupId = ref("");
  const declineRequestId = ref("");
  const declineRequestGroupId = ref("");
  /** 「回答问题 / 重试」入口的登记表：entryId -> 优先级（大者优先，全局只显示一个）。 */
  const entryClaims = ref<Record<string, number>>({});

  /* -------------------------------------------------------------- getters */

  /** 当前弹窗要呈现的组：waiting 优先；否则是可重试续作的 answered。 */
  const activeGroup = computed<QuestionGroupView | null>(() => {
    if (isWaiting(pending.value)) return pending.value;
    return retryable.value;
  });

  /** 读取开始序号的只读视图（调用方只读，不能改它）。 */
  const readSeq = computed(() => readSeqCounter.value);

  /** 是否还有 waiting 组（门禁是否生效的唯一判据）。 */
  const hasWaiting = computed(() => isWaiting(pending.value));

  /** 门禁原因：不为 null 时禁止一切「提交 / 发送」动作。 */
  const sendBlockedReason = computed<string | null>(() =>
    hasWaiting.value ? QUESTIONS_BLOCK_REASON : null,
  );
  const canSend = computed(() => sendBlockedReason.value === null);

  /** 弹窗真正可见：展开 + 有组 + 不是被用户收起的那一组。 */
  const visible = computed(() => {
    if (!expanded.value) return false;
    const group = activeGroup.value;
    if (!group) return false;
    return dismissedGroupId.value !== groupIdOf(group);
  });

  /** 入口归属：同时挂载的 Composer / 互动提交区只有一个能显示「回答问题」。 */
  const entryOwner = computed<string | null>(() => {
    const entries = Object.entries(entryClaims.value);
    if (!entries.length) return null;
    entries.sort((left, right) => {
      if (right[1] !== left[1]) return right[1] - left[1];
      return left[0].localeCompare(right[0]);
    });
    return entries[0]?.[0] ?? null;
  });

  /** 续作失败后、弹窗被收起时的「重试」小入口（门禁已解除，不属于发送区门禁）。 */
  const retryEntryVisible = computed(
    () => !sendBlockedReason.value && Boolean(retryable.value) && !visible.value,
  );

  /** 某块区域是否该显示唯一入口（回答问题 / 重试续作）。 */
  function answersEntryVisibleFor(entryId: string): boolean {
    if (!entryId || entryOwner.value !== entryId) return false;
    return Boolean(sendBlockedReason.value) || retryEntryVisible.value;
  }

  function draftsFor(groupId: string): Record<string, QuestionDraftValue> {
    return drafts.value[groupId] ?? {};
  }

  function draftFor(groupId: string, questionId: string): QuestionDraftValue | undefined {
    return draftsFor(groupId)[questionId];
  }

  function errorFor(questionId: string): string {
    return errors.value[questionId] ?? "";
  }

  /** 第一条有错误的题（按题目顺序；没有就空串）—— 弹窗滚动 / 聚焦的依据。 */
  const firstErrorQuestionId = computed<string>(() => {
    const group = activeGroup.value;
    for (const question of group?.questions ?? []) {
      if (errorFor(question.questionId)) return question.questionId;
    }
    return "";
  });

  /* -------------------------------------------------------------- actions */

  function claimEntry(entryId: string, priority = 0): void {
    const id = String(entryId ?? "").trim();
    if (!id) return;
    entryClaims.value = { ...entryClaims.value, [id]: Number(priority) || 0 };
  }

  function releaseEntry(entryId: string): void {
    const id = String(entryId ?? "").trim();
    if (!id || !(id in entryClaims.value)) return;
    const next = { ...entryClaims.value };
    delete next[id];
    entryClaims.value = next;
  }

  /** 换组：清掉与旧组绑定的稳定请求标识、提交状态与逐题错误；草稿按组保留。 */
  function applyGroupTransition(previousId: string, nextId: string): void {
    if (previousId === nextId) return;
    answerRequestId.value = "";
    answerRequestGroupId.value = "";
    continuationRequestId.value = "";
    continuationRequestGroupId.value = "";
    declineRequestId.value = "";
    declineRequestGroupId.value = "";
    submitState.value = "idle";
    errors.value = {};
    errorFocusToken.value = 0;
    lastError.value = null;
    if (expanded.value) {
      expanded.value = false;
      collapsed.value = true;
    }
  }

  function applyPending(data: {
    pending?: QuestionGroupView | null;
    retryable?: QuestionGroupView | null;
    revision?: number;
  }): void {
    const nextPending = isWaiting(data.pending ?? null) ? (data.pending as QuestionGroupView) : null;
    const nextRetryable = data.retryable ?? null;
    const previousActiveId = groupIdOf(activeGroup.value);
    pending.value = nextPending;
    retryable.value = nextRetryable;
    revision.value = typeof data.revision === "number" ? data.revision : revision.value;
    applyGroupTransition(previousActiveId, groupIdOf(activeGroup.value));
    // 被收起的是上一组时，新一组允许自动打开；被收起的还是同一组则保持收起。
    if (dismissedGroupId.value && dismissedGroupId.value !== groupIdOf(activeGroup.value)) {
      dismissedGroupId.value = "";
    }
  }

  let refreshAgain = false;
  /** 正在进行的读取：并发的 refresh() 都等同一份链，保证 await 返回时已读到最新事实。 */
  let refreshInFlight: Promise<void> | null = null;

  /**
   * 读服务端的权威待答状态。
   *
   * 失败**不伪造空**：保留上一次读到的状态，把原因放进 lastError；
   * 页面刷新 / 重连 / 启动都走这一个入口（事件只要求重读，不带状态）。
   *
   * 并发调用（事件重放、动作后的刷新）不再「直接返回」：它们等同一份链，
   * 期间到来的请求会在本轮之后再读一次 —— 这样 `await refresh()` 返回时，
   * 调用方拿到的一定是这道请求**之后**读到的权威状态，不会把旧 waiting 写回去。
   */
  function refresh(): Promise<void> {
    if (refreshInFlight) {
      refreshAgain = true;
      return refreshInFlight;
    }
    refreshInFlight = (async () => {
      refreshing.value = true;
      try {
        do {
          refreshAgain = false;
          try {
            // 每一轮 do/while 都是一次**真实**读取：先计数，再发请求（开始顺序）。
            readSeqCounter.value += 1;
            const data = await fetchPendingQuestions();
            if (data && data.ok !== false) {
              applyPending(data);
              // 读成功才清掉「读不到」的旧原因；不碰答题失败的原因。
              if (lastError.value && lastError.value.startsWith("暂时读不到")) lastError.value = null;
            }
          } catch (error) {
            lastError.value = `暂时读不到待回答的问题：${readableError(error, "网络没有响应")}`;
          }
        } while (refreshAgain);
      } finally {
        refreshing.value = false;
        refreshInFlight = null;
      }
    })();
    return refreshInFlight;
  }

  /** 打开弹窗（用户点「回答问题 / 重试」或自动打开时调用）。 */
  function open(): void {
    const group = activeGroup.value;
    if (!group) return;
    expanded.value = true;
    collapsed.value = false;
    if (dismissedGroupId.value === groupIdOf(group)) dismissedGroupId.value = "";
  }

  /** 收起弹窗：只改前端，不写服务端；同一组在事件重放 / 刷新后保持收起。 */
  function collapse(): void {
    if (submitState.value === "submitting" || submitState.value === "retrying") return;
    expanded.value = false;
    collapsed.value = true;
    const group = activeGroup.value;
    if (group) dismissedGroupId.value = groupIdOf(group);
  }

  /**
   * 写一道题的草稿。
   *
   * 冻结签名是 `setDraft(groupId, questionId, value)`；同时兼容旧的两参调用
   * `setDraft(questionId, value)`（写到当前弹窗的组）。三参但第一个参数既不是
   * 已知 groupId、也不是当前组时，也按旧两参解释 —— 旧调用方不会静默写错键。
   */
  function setDraft(
    groupIdOrQuestionId: string,
    questionIdOrValue: string | string[],
    valueMaybe?: string | string[],
  ): void {
    const currentGroupId = groupIdOf(activeGroup.value);
    const first = String(groupIdOrQuestionId ?? "");
    const looksLikeGroup =
      Boolean(first) &&
      (first === currentGroupId || Object.prototype.hasOwnProperty.call(drafts.value, first));
    let groupId: string;
    let questionId: string;
    let value: QuestionDraftValue;
    if (valueMaybe !== undefined && looksLikeGroup) {
      groupId = first;
      questionId = String(questionIdOrValue ?? "");
      value = valueMaybe;
    } else {
      groupId = currentGroupId;
      questionId = first;
      value = questionIdOrValue;
    }
    if (!groupId || !questionId) return;
    const bucket = { ...(drafts.value[groupId] ?? {}) };
    bucket[questionId] = value;
    drafts.value = { ...drafts.value, [groupId]: bucket };
    if (errors.value[questionId]) {
      const next = { ...errors.value };
      delete next[questionId];
      errors.value = next;
    }
  }

  function clearDrafts(groupId: string): void {
    if (!groupId || !(groupId in drafts.value)) return;
    const next = { ...drafts.value };
    delete next[groupId];
    drafts.value = next;
  }

  /** 把当前草稿按契约组装成 answers（未填的题也带上，由服务端给出逐题错误）。 */
  function buildAnswers(group: QuestionGroupView): QuestionAnswerInput[] {
    const bucket = draftsFor(groupIdOf(group));
    return (group.questions ?? []).map((question) => {
      const value = bucket[question.questionId];
      if (question.kind === "choice") {
        const chosen = Array.isArray(value) ? value[0] ?? "" : typeof value === "string" ? value : "";
        return chosen
          ? { questionId: question.questionId, optionIds: [chosen] }
          : { questionId: question.questionId };
      }
      return {
        questionId: question.questionId,
        text: typeof value === "string" ? value : "",
      };
    });
  }

  /** 稳定幂等键：同一个组内复用，成功 / 换组后由 settleGroup / 换组逻辑清空。 */
  function ensureRequestId(
    requestId: Ref<string>,
    requestGroupId: Ref<string>,
    groupId: string,
  ): string {
    if (!requestId.value || requestGroupId.value !== groupId) {
      requestId.value = createQuestionRequestId();
      requestGroupId.value = groupId;
    }
    return requestId.value;
  }

  /** 组已经落定（成功 / 拒绝 / 过期）：清输入、收起、回到服务端权威状态。 */
  function settleGroup(groupId: string): void {
    clearDrafts(groupId);
    if (groupIdOf(pending.value) === groupId) pending.value = null;
    if (groupIdOf(retryable.value) === groupId) retryable.value = null;
    answerRequestId.value = "";
    answerRequestGroupId.value = "";
    continuationRequestId.value = "";
    continuationRequestGroupId.value = "";
    declineRequestId.value = "";
    declineRequestGroupId.value = "";
    submitState.value = "idle";
    errors.value = {};
    errorFocusToken.value = 0;
    expanded.value = false;
    collapsed.value = true;
    dismissedGroupId.value = groupId;
    void refresh();
  }

  /**
   * 提交整组答案。
   *
   * - 稳定 requestId：双击 / 失败重试都复用同一个（服务端按它幂等）；
   * - 400 answer_invalid：按题把 errors 落到题下，保留输入；
   * - 200 且续作失败：submitState='saved'，答案保留、弹窗保留重试；
   * - 其它 409（已被提交 / 已拒答 / 不存在）：不假装保存，刷新回服务端状态。
   */
  async function submit(): Promise<boolean> {
    const group = isWaiting(pending.value) ? pending.value : null;
    if (!group) return false;
    if (submitState.value === "submitting" || submitState.value === "retrying") return false;
    const groupId = groupIdOf(group);
    const requestId = ensureRequestId(answerRequestId, answerRequestGroupId, groupId);
    submitState.value = "submitting";
    errors.value = {};
    lastError.value = null;
    try {
      const result = await submitQuestionAnswers(groupId, requestId, buildAnswers(group));
      // 200 = 答案已保存：服务端组是权威；旧后端没回 group 时至少把本组标成 answered（不再门禁）。
      const answeredGroup = result.group ?? { ...group, state: "answered" as const };
      if (typeof result.revision === "number") revision.value = result.revision;
      const continuation = result.continuation ?? null;
      if (!continuationStarted(continuation)) {
        // 契约语义（D 按它断言）：答案已保存 + 续作失败 => pending 为空、retryable 非空、弹窗保留重试。
        submitState.value = "saved";
        pending.value = null;
        retryable.value = answeredGroup;
        expanded.value = true;
        collapsed.value = false;
        dismissedGroupId.value = "";
        lastError.value = continuation?.reason
          ? `答案已经保存，但继续原任务时失败了：${continuation.reason}`
          : "答案已经保存，但继续原任务时失败了。可以重试。";
        return true;
      }
      pending.value = null;
      settleGroup(groupId);
      // 答案已保存是这一组最后一次真实结果：即使续作已开始，也保留 saved 事实，
      // 直到换组 / 下一次提问（弹窗已收起，界面不额外显示确认文案）。
      submitState.value = "saved";
      return true;
    } catch (error) {
      const detail = questionApiError(error);
      if (detail.code === "answer_invalid" && detail.errors.length) {
        // 逐题绑定：只认这一组里真实存在的 questionId；对应不到题的协议错误
        // 不伪造一道题，统一并到组级提示里（用户可以读，而不是看到 JSON）。
        const known = new Set((group.questions ?? []).map((item) => item.questionId));
        const next: Record<string, string> = {};
        let unbound = 0;
        for (const item of detail.errors) {
          if (item.questionId && known.has(item.questionId)) {
            next[item.questionId] = questionErrorText(item);
          } else {
            unbound += 1;
          }
        }
        errors.value = next;
        submitState.value = "failed";
        expanded.value = true;
        collapsed.value = false;
        const groupText =
          detail.reason ||
          detail.message ||
          "有答案没有通过校验，请按题下的提示修改后重新提交。";
        lastError.value =
          unbound && !Object.keys(next).length
            ? groupText + "（有 " + unbound + " 条提示对不上题目，请刷新后重试）"
            : groupText;
        // 一次失败只定位一次：第一条错误题（弹窗负责滚动 + 聚焦）。
        if (Object.keys(next).length) errorFocusToken.value += 1;
        return false;
      }
      if (detail.code === "question_already_answered" || detail.code === "question_declined") {
        lastError.value =
          detail.code === "question_declined"
            ? "这组问题已经被明确不回答，发送已经恢复。"
            : "这组问题已经在别处提交过了，正在同步最新状态。";
        settleGroup(groupId);
        return false;
      }
      if (detail.code === "question_not_found" || detail.status === 404) {
        lastError.value = "这组问题已经不存在（可能已经过期），正在同步最新状态。";
        settleGroup(groupId);
        return false;
      }
      submitState.value = "failed";
      expanded.value = true;
      collapsed.value = false;
      // 组级失败只用受控文案：网络 / 服务端故障都不把接口原文带进弹窗。
      const groupError = `回答没有保存：${readableError(error, "请稍后再试。")}`;
      lastError.value = groupError;
      // 组级错误保留 __group__ 键（弹窗只在题下渲染真实题目，不会把它当某道题），
      // 便于失败状态有统一的可断言事实；正文仍是受控文案。
      errors.value = { __group__: groupError };
      return false;
    }
  }

  /** 答案已保存但续作失败的重试（不重写答案）；稳定 requestId 保证重复点击幂等。 */
  async function retryContinuation(): Promise<boolean> {
    const group = retryable.value && isWaiting(pending.value) === false ? retryable.value : null;
    if (!group) return false;
    if (submitState.value === "submitting" || submitState.value === "retrying") return false;
    const groupId = groupIdOf(group);
    const requestId = ensureRequestId(
      continuationRequestId,
      continuationRequestGroupId,
      groupId,
    );
    submitState.value = "retrying";
    lastError.value = null;
    try {
      const result = await retryQuestionContinuation(groupId, requestId);
      const continuation = result?.continuation ?? (result as unknown as { ok?: boolean; state?: string });
      if (continuationStarted(continuation)) {
        submitState.value = "idle";
        settleGroup(groupId);
        return true;
      }
      submitState.value = "saved";
      expanded.value = true;
      collapsed.value = false;
      dismissedGroupId.value = "";
      lastError.value =
        (continuation as { reason?: string } | null)?.reason
          ? `续作仍然没有开始：${(continuation as { reason?: string }).reason}`
          : "续作仍然没有开始，可以稍后再试。";
      return false;
    } catch (error) {
      const detail = questionApiError(error);
      if (detail.code === "question_already_answered" || detail.code === "question_declined") {
        lastError.value =
          detail.reason || detail.message || "这组问题的状态已经变化，正在同步最新状态。";
        settleGroup(groupId);
        return false;
      }
      submitState.value = "saved";
      expanded.value = true;
      collapsed.value = false;
      lastError.value = `重试没有成功：${readableError(error, "网络没有响应")}`;
      return false;
    }
  }

  /** 明确不回答：服务端 declined，结束本组与等待中的续作，门禁解除。 */
  async function decline(): Promise<boolean> {
    const group = isWaiting(pending.value) ? pending.value : null;
    if (!group) return false;
    if (submitState.value === "submitting" || submitState.value === "retrying") return false;
    const groupId = groupIdOf(group);
    const requestId = ensureRequestId(declineRequestId, declineRequestGroupId, groupId);
    submitState.value = "submitting";
    lastError.value = null;
    try {
      await declineQuestionGroup(groupId, requestId);
      settleGroup(groupId);
      return true;
    } catch (error) {
      const detail = questionApiError(error);
      if (detail.code === "question_already_answered" || detail.code === "question_declined") {
        settleGroup(groupId);
        return false;
      }
      if (detail.code === "question_not_found" || detail.status === 404) {
        settleGroup(groupId);
        return false;
      }
      submitState.value = "failed";
      expanded.value = true;
      collapsed.value = false;
      lastError.value = `没有提交「不回答」：${readableError(error, "网络没有响应")}`;
      return false;
    }
  }

  /**
   * 自动打开的**唯一规则**（App.vue 在仲裁允许时调用）：
   * 页面与组来源一致（normal→对话页，interactive→互动页）且没有被收起时展开。
   */
  function autoOpen(page: QuestionsPage): boolean {
    const group = isWaiting(pending.value) ? pending.value : null;
    if (!group) return false;
    const wanted: QuestionsPage = group.mode === "interactive" ? "interactive" : "conversation";
    if (wanted !== page) return false;
    if (expanded.value) return true;
    if (dismissedGroupId.value === groupIdOf(group)) return false;
    open();
    return true;
  }

  /** 测试 / 登出收口：把内存状态清回初始（不发请求）。 */
  function resetForTest(): void {
    pending.value = null;
    retryable.value = null;
    revision.value = 0;
    expanded.value = false;
    collapsed.value = true;
    drafts.value = {};
    submitState.value = "idle";
    errors.value = {};
    errorFocusToken.value = 0;
    lastError.value = null;
    dismissedGroupId.value = "";
    answerRequestId.value = "";
    answerRequestGroupId.value = "";
    continuationRequestId.value = "";
    continuationRequestGroupId.value = "";
    declineRequestId.value = "";
    declineRequestGroupId.value = "";
    entryClaims.value = {};
  }

  return {
    // state
    pending,
    retryable,
    revision,
    expanded,
    collapsed,
    drafts,
    submitState,
    errors,
    lastError,
    errorFocusToken,
    dismissedGroupId,
    refreshing,
    readSeq,
    // getters
    activeGroup,
    hasWaiting,
    sendBlockedReason,
    canSend,
    visible,
    entryOwner,
    retryEntryVisible,
    answersEntryVisibleFor,
    draftsFor,
    draftFor,
    errorFor,
    firstErrorQuestionId,
    // actions
    refresh,
    open,
    collapse,
    setDraft,
    submit,
    retryContinuation,
    decline,
    autoOpen,
    claimEntry,
    releaseEntry,
    resetForTest,
  };
});
