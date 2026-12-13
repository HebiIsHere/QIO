/**
 * 统一提问（ask_user）接口客户端 —— 契约 §5 / §8（2026-12-12 冻结）。
 *
 * 纪律：
 * - 只用契约里的路径、字段名与错误码；不发明第二套状态；
 * - 失败必须抛出可读错误（ApiError 带状态码与 body），由 store 决定展示；
 * - 这里的类型就是 `QuestionGroup.public()` 的 camelCase 形状（后端唯一出参）。
 */
import { request } from "./api";

export type QuestionKind = "text" | "choice";
export type QuestionMode = "normal" | "interactive";
export type QuestionDelivery = "chat" | "plan" | "execute";
export type QuestionGroupState = "waiting" | "answered" | "declined";
export type QuestionContinuationState = "none" | "starting" | "started" | "failed";

/** 选择题的一个选项（后端 QuestionOption.public()）。 */
export interface QuestionOptionView {
  optionId: string;
  label: string;
}

/** 一道题（后端 Question.public()）：text 填空 / choice 单选。 */
export interface QuestionView {
  questionId: string;
  kind: QuestionKind;
  prompt: string;
  /** 仅后端给了才出现（空字符串会被省略）。 */
  placeholder?: string;
  /** 仅 choice 题有。 */
  options?: QuestionOptionView[];
}

/** 已保存的一道答案（后端 AnswerItem.public()）。 */
export interface QuestionAnswerView {
  questionId: string;
  text?: string;
  optionIds?: string[];
}

/** 续作状态（answers 响应里的 continuation 段）。 */
export interface QuestionContinuationView {
  ok: boolean;
  state: QuestionContinuationState | (string & {});
  turnId: string;
  code: string;
  reason: string;
  retryable: boolean;
}

/** 一组问题（后端 QuestionGroup.public()）；前端不推断服务端内部字段。 */
export interface QuestionGroupView {
  questionGroupId: string;
  turnId: string;
  topicId: string;
  mode: QuestionMode | (string & {});
  delivery: QuestionDelivery | (string & {});
  boardId: string;
  submissionId: string;
  intro: string;
  questions: QuestionView[];
  answers: QuestionAnswerView[];
  state: QuestionGroupState | (string & {});
  continuation: {
    state: QuestionContinuationState | (string & {});
    turnId: string;
    code: string;
    reason: string;
  };
  canRetryContinuation: boolean;
  createdAt: string;
  updatedAt: string;
  answeredAt: string;
  declinedAt: string;
}

/** GET /api/questions/pending */
export interface PendingQuestionsView {
  ok: boolean;
  pending: QuestionGroupView | null;
  retryable: QuestionGroupView | null;
  revision: number;
}

/** POST /api/questions/{group_id}/answers 请求体里的一道答案。 */
export interface QuestionAnswerInput {
  questionId: string;
  text?: string;
  optionIds?: string[];
}

/** POST answers 成功响应（200；答案已保存，续作可能失败）。 */
export interface SubmitAnswersView {
  ok: boolean;
  questionGroupId: string;
  state: QuestionGroupState | (string & {});
  replayed: boolean;
  continuation: QuestionContinuationView;
  group: QuestionGroupView;
  /** A 的实现附带：当前待答修订号（前端只存不推断）。 */
  revision?: number;
}

/** POST decline 响应。 */
export interface DeclineGroupView {
  ok: boolean;
  state: QuestionGroupState | (string & {});
  replayed: boolean;
  group: QuestionGroupView;
}

/** POST continuation 响应：与 answers 的 continuation 段同形（可能再带 group）。 */
export interface RetryContinuationView {
  ok: boolean;
  continuation: QuestionContinuationView;
  group?: QuestionGroupView;
  state?: QuestionGroupState | (string & {});
  replayed?: boolean;
}

/** 校验失败里的逐题错误（契约 §5：errors: [{questionId, code, message}]）。 */
export interface QuestionAnswerErrorView {
  questionId: string;
  code: string;
  message: string;
}

/**
 * 从 ApiError 的 body 里取出契约错误（`{"detail": {"error": ...}}`）。
 *
 * 不做中文句子匹配：调用方按 code 分支；旧后端没有结构化 body 时
 * 只得到空 code 与 ApiError 自带的可读 message。
 */
export interface QuestionApiErrorView {
  status: number;
  code: string;
  /**
   * 服务端**面向用户**的 message（detail.message）。
   *
   * 只来自结构化响应体；**绝不**退回到 ApiError 自带的
   * `路径 -> 400: {json}` 那句话 —— 那句话是给开发者排障的，不是给用户看的。
   * 没有结构化 message 时为空串，调用方按 code/status 用受控文案。
   */
  message: string;
  /** 服务端面向用户的原因（detail.reason；answer_invalid 等会带）。 */
  reason: string;
  errors: QuestionAnswerErrorView[];
  /** 409 question_already_answered / question_declined 会带。 */
  state: string;
  questionGroupId: string;
  /** 响应体是结构化 detail 对象（false = 网络故障 / 非 JSON 响应）。 */
  structured: boolean;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

/**
 * 这句话是不是「接口排障文本」而不是用户文案。
 *
 * `ApiError.message` 的形状是 `/api/... -> 400: {json}`（还带一段响应体）：
 * 它只该出现在日志 / trace 里，**不能**被弹窗直接渲染。网络层的普通 Error
 * （`Failed to fetch`、`网络断开`）不是排障文本，仍可如实呈现。
 */
export function looksLikeProtocolText(text: string): boolean {
  const value = String(text ?? "").trim();
  if (!value) return false;
  if (/^[{[]/.test(value)) return true;
  if (/\s->\s*[1-5]\d\d\s*:/.test(value)) return true;
  if (value.includes('"detail"')) return true;
  return false;
}

export function questionApiError(error: unknown): QuestionApiErrorView {
  const status = Number((error as { status?: unknown } | null)?.status ?? 0) || 0;
  const outer = asRecord((error as { body?: unknown } | null)?.body);
  const detailRecord = asRecord(outer?.detail);
  // 只有对象形状的 detail 才是结构化响应；detail 是字符串（FastAPI 的纯文本
  // detail）时**不**把整个 body 当成 detail 去读（避免读错字段）。
  const detail = detailRecord ?? (outer && outer.detail === undefined ? outer : null);
  const code = String(detail?.error ?? "").trim();
  const errors: QuestionAnswerErrorView[] = [];
  const rawErrors = detail?.errors;
  if (Array.isArray(rawErrors)) {
    for (const item of rawErrors) {
      const row = asRecord(item);
      if (!row) continue;
      errors.push({
        questionId: String(row.questionId ?? row.question_id ?? "").trim(),
        code: String(row.code ?? "").trim(),
        message: String(row.message ?? "").trim(),
      });
    }
  }
  const serverMessage = String(detail?.message ?? "").trim();
  const reason = String(detail?.reason ?? "").trim();
  const generic = String((error as Error | null)?.message ?? "").trim();
  // 结构化响应体存在时不再退回到 Error.message（那是 ApiError 的排障文本）；
  // 没有响应体时（网络层失败 / 超时）普通 Error.message 才是可读事实。
  const message =
    serverMessage || (detail ? "" : looksLikeProtocolText(generic) ? "" : generic);
  return {
    status,
    code,
    message,
    reason,
    errors,
    state: String(detail?.state ?? "").trim(),
    questionGroupId: String(detail?.questionGroupId ?? detail?.question_group_id ?? "").trim(),
    structured: Boolean(detail),
  };
}

/** 待回答问题的权威读取（只读；实例级全局门禁的唯一来源）。 */
export function fetchPendingQuestions(): Promise<PendingQuestionsView> {
  return request<PendingQuestionsView>("/api/questions/pending");
}

/** 提交整组答案；requestId 是稳定幂等键（双击 / 重试复用同一个）。 */
export function submitQuestionAnswers(
  questionGroupId: string,
  requestId: string,
  answers: QuestionAnswerInput[],
): Promise<SubmitAnswersView> {
  return request<SubmitAnswersView>(
    `/api/questions/${encodeURIComponent(questionGroupId)}/answers`,
    { method: "POST", body: JSON.stringify({ requestId, answers }) },
  );
}

/** 明确不回答：结束本组与等待中的续作（发送门禁随之解除）。 */
export function declineQuestionGroup(
  questionGroupId: string,
  requestId: string,
): Promise<DeclineGroupView> {
  return request<DeclineGroupView>(
    `/api/questions/${encodeURIComponent(questionGroupId)}/decline`,
    { method: "POST", body: JSON.stringify({ requestId }) },
  );
}

/** 答案已保存但续作失败时的重试入口（不重写答案）。 */
export function retryQuestionContinuation(
  questionGroupId: string,
  requestId: string,
): Promise<RetryContinuationView> {
  return request<RetryContinuationView>(
    `/api/questions/${encodeURIComponent(questionGroupId)}/continuation`,
    { method: "POST", body: JSON.stringify({ requestId }) },
  );
}
