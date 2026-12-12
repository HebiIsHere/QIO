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
  message: string;
  errors: QuestionAnswerErrorView[];
  /** 409 question_already_answered / question_declined 会带。 */
  state: string;
  questionGroupId: string;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

export function questionApiError(error: unknown): QuestionApiErrorView {
  const status = Number((error as { status?: unknown } | null)?.status ?? 0) || 0;
  const outer = asRecord((error as { body?: unknown } | null)?.body);
  const detail = asRecord(outer?.detail) ?? outer;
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
  return {
    status,
    code,
    message: String(detail?.message ?? (error as Error | null)?.message ?? "").trim(),
    errors,
    state: String(detail?.state ?? "").trim(),
    questionGroupId: String(detail?.questionGroupId ?? detail?.question_group_id ?? "").trim(),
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
