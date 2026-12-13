<script setup lang="ts">
/**
 * 统一提问弹窗（契约 §8）。
 *
 * 结构契约：
 * - 复用 QModal（modalId="ask-user"，modalKind="confirm"）：标题居中、14px 圆角、
 *   主题变量、焦点陷阱与关闭后焦点归还；审批弹窗优先级更高（仲裁器统一处理）；
 * - × / Esc / 「稍后回答」走**同一个** `collapse()`（只改前端，不写服务端）；
 * - 正文溢出滚动，底部三个动作始终可见（`不回答` / `稍后回答` / `提交回答`）；
 * - 不主动抢首屏输入框焦点（QModal 的既有规则），Tab 可以进入；
 * - 输入法：组字中的 Enter 不提交；textarea 内 Enter 换行，Ctrl/Cmd+Enter 提交；
 * - 答案已保存但续作失败：只呈现「已保存 + 重试」，不伪装成失败、也不让人重填。
 */
import { computed, nextTick, watch } from "vue";
import QModal from "../ui/QModal.vue";
import { useQuestionsStore } from "../../stores/questions";
import type { QuestionView } from "../../services/questions";

const questions = useQuestionsStore();

const busy = computed(
  () => questions.submitState === "submitting" || questions.submitState === "retrying",
);
const group = computed(() => questions.activeGroup);
const waiting = computed(() => questions.hasWaiting);
/** 答案已保存、续作没开始的视图（含刷新后从 retryable 恢复的）。 */
const retryMode = computed(() => !waiting.value && Boolean(group.value));
const intro = computed(() => String(group.value?.intro ?? "").trim());
/**
 * 短 intro 当标题用；长 intro 放进正文。
 * 标题栏中间列只有面板宽度的 ~55%（560px 面板约 280px），14px 中文一行约 20 字：
 * 超过 16 字就会折成两三行、把标题挤成正文，因此这里只让短句升级为标题。
 */
const title = computed(() =>
  intro.value && intro.value.length <= 16 ? intro.value : "需要你补充一点信息",
);
const questionsList = computed<QuestionView[]>(() => group.value?.questions ?? []);
const savedAnswers = computed(() => {
  const bucket: Record<string, string> = {};
  for (const answer of group.value?.answers ?? []) {
    const label =
      answer.text ??
      (answer.optionIds ?? [])
        .map((id) => optionLabel(answer.questionId, id))
        .filter(Boolean)
        .join("、");
    bucket[answer.questionId] = label;
  }
  return bucket;
});

function optionLabel(questionId: string, optionId: string): string {
  const question = questionsList.value.find((item) => item.questionId === questionId);
  return question?.options?.find((option) => option.optionId === optionId)?.label ?? optionId;
}

function promptId(index: number): string {
  return `ask-user-prompt-${index}`;
}

function valueOf(question: QuestionView): string {
  const value = group.value ? questions.draftFor(group.value.questionGroupId, question.questionId) : "";
  if (Array.isArray(value)) return value[0] ?? "";
  return typeof value === "string" ? value : "";
}

function questionGroupId(): string {
  return String(group.value?.questionGroupId ?? "");
}

function onTextInput(question: QuestionView, event: Event): void {
  const groupId = questionGroupId();
  if (!groupId) return;
  questions.setDraft(groupId, question.questionId, (event.target as HTMLTextAreaElement).value);
}

function choose(question: QuestionView, optionId: string): void {
  const groupId = questionGroupId();
  if (!groupId) return;
  questions.setDraft(groupId, question.questionId, optionId);
}

function errorFor(question: QuestionView): string {
  return questions.errorFor(question.questionId);
}

/**
 * 把视野与焦点送到**第一条有错误的题**（#13）。
 *
 * store 的 `errorFocusToken` 只在一次「逐题校验失败」时递增：用户改正输入会清掉
 * 某一条错误，但不会反复抢焦点。题目多到滚出可视区时，光有题下提示等于没提示。
 */
function locateFirstError(): void {
  const questionId = questions.firstErrorQuestionId;
  if (!questionId) return;
  const panel = document.querySelector('[data-modal-id="ask-user"]');
  if (!panel) return;
  const row = panel.querySelector<HTMLElement>(
    `[data-test="ask-user-row-${questionId}"]`,
  );
  if (!row) return;
  if (typeof row.scrollIntoView === "function") {
    row.scrollIntoView({ block: "nearest" });
  }
  const focusable = row.querySelector<HTMLElement>(
    "textarea, input[type=\"radio\"], button, [tabindex]",
  );
  focusable?.focus();
}

watch(
  () => questions.errorFocusToken,
  async (token) => {
    if (!token) return;
    await nextTick();
    locateFirstError();
  },
);

function onSubmit(): void {
  if (busy.value || !waiting.value) return;
  void questions.submit();
}

function onDecline(): void {
  if (busy.value || !waiting.value) return;
  void questions.decline();
}

function onRetry(): void {
  if (busy.value) return;
  void questions.retryContinuation();
}

/**
 * Enter 语义：组字中不处理；textarea 内 Enter 换行、Ctrl/Cmd+Enter 提交；
 * 其余位置（单选的 radio / 正文）Enter 直接提交，键盘用户可以一路完成。
 */
function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key !== "Enter") return;
  const target = event.target as HTMLElement | null;
  const tag = target?.tagName ?? "";
  if (tag === "BUTTON") return;
  const inTextarea = tag === "TEXTAREA";
  if (inTextarea && !event.ctrlKey && !event.metaKey) return;
  event.preventDefault();
  if (waiting.value) onSubmit();
  else onRetry();
}
</script>

<template>
  <QModal
    :open="questions.visible"
    :title="title"
    modal-id="ask-user"
    modal-kind="confirm"
    :dismissible="true"
    :busy="busy"
    width="560px"
    @close="questions.collapse()"
  >
    <div class="ask-user" data-test="ask-user-body" @keydown="onKeydown">
      <p v-if="intro && title !== intro" class="ask-intro">{{ intro }}</p>
      <p
        v-if="questions.lastError"
        class="ask-banner"
        :class="{ 'ask-banner--error': questions.submitState === 'failed' }"
        role="alert"
        data-test="ask-user-error"
      >
        {{ questions.lastError }}
      </p>

      <template v-if="retryMode && group">
        <p class="ask-banner ask-banner--saved" role="status" data-test="ask-user-saved">
          这一组问题的答案已经保存。继续原任务时没有成功，可以重试；重新回答不会改变已保存的答案。
        </p>
        <ul class="ask-saved-list">
          <li v-for="(question, index) in questionsList" :key="question.questionId" class="ask-saved-row">
            <p class="ask-q__prompt">
              <span class="ask-q__index mono" aria-hidden="true">{{ index + 1 }}</span>
              {{ question.prompt }}
            </p>
            <p class="ask-saved-answer">
              {{ savedAnswers[question.questionId] || "（没有填写）" }}
            </p>
          </li>
        </ul>
      </template>

      <template v-else>
        <ol class="ask-list">
          <li
            v-for="(question, index) in questionsList"
            :key="question.questionId"
            class="ask-q"
            :data-test="`ask-user-row-${question.questionId}`"
          >
            <p :id="promptId(index)" class="ask-q__prompt">
              <span class="ask-q__index mono" aria-hidden="true">{{ index + 1 }}</span>
              {{ question.prompt }}
            </p>

            <template v-if="question.kind === 'choice'">
              <div class="ask-choices" role="radiogroup" :aria-labelledby="promptId(index)">
                <label
                  v-for="option in question.options ?? []"
                  :key="option.optionId"
                  class="ask-choice"
                  :class="{ 'is-selected': valueOf(question) === option.optionId }"
                >
                  <input
                    class="ask-choice__input"
                    type="radio"
                    :name="`ask-${group?.questionGroupId ?? ''}-${question.questionId}`"
                    :value="option.optionId"
                    :checked="valueOf(question) === option.optionId"
                    @change="choose(question, option.optionId)"
                  />
                  <span class="ask-choice__dot" aria-hidden="true" />
                  <span class="ask-choice__label">{{ option.label }}</span>
                </label>
              </div>
            </template>

            <textarea
              v-else
              class="qio-input ask-text"
              rows="2"
              :value="valueOf(question)"
              :placeholder="question.placeholder || '在这里填写'"
              :aria-labelledby="promptId(index)"
              @input="onTextInput(question, $event)"
            ></textarea>

            <p
              v-if="errorFor(question)"
              class="ask-q__error"
              role="alert"
              :data-test="`ask-user-error-${question.questionId}`"
            >
              {{ errorFor(question) }}
            </p>
          </li>
        </ol>
      </template>
    </div>

    <template #footer>
      <template v-if="retryMode">
        <button class="qio-btn quiet" type="button" :disabled="busy" @click="questions.collapse()">
          稍后回答
        </button>
        <button
          class="qio-btn primary"
          type="button"
          :disabled="busy"
          data-test="ask-user-retry"
          @click="onRetry"
        >
          {{ questions.submitState === "retrying" ? "正在重试…" : "重试" }}
        </button>
      </template>
      <template v-else>
        <button
          class="qio-btn danger ask-user-decline"
          type="button"
          :disabled="busy"
          data-test="ask-user-decline"
          @click="onDecline"
        >
          不回答
        </button>
        <button
          class="qio-btn quiet"
          type="button"
          :disabled="busy"
          data-test="ask-user-later"
          @click="questions.collapse()"
        >
          稍后回答
        </button>
        <button
          class="qio-btn primary"
          type="button"
          :disabled="busy"
          data-test="ask-user-submit"
          :aria-busy="questions.submitState === 'submitting' ? 'true' : 'false'"
          @click="onSubmit"
        >
          {{ questions.submitState === "submitting" ? "正在提交…" : "提交回答" }}
        </button>
      </template>
    </template>
  </QModal>
</template>

<style scoped>
/*
 * QModal 的根是 Teleport：父组件的 scoped 属性不会落到传送出去的遮罩上，
 * 所以这里用「只命中本弹窗 data-modal-id」的全局选择器，而不是 :deep（会静默失效）。
 * 标题用衬线（设计规范：标题/话题=衬线），正文保持无衬线。
 */
:global(.qio-modal[data-modal-id="ask-user"] .qio-modal-title) {
  font-family: var(--serif);
}
/* 面板本身不滚动：滚动只发生在正文，底部动作始终可见。 */
:global(.qio-modal[data-modal-id="ask-user"]) {
  overflow: hidden;
}
:global(.qio-modal[data-modal-id="ask-user"] .qio-modal-body) {
  min-height: 0;
  text-align: left;
}
.ask-user {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  min-width: 0;
  text-align: left;
  /* 题目多于可见高度时只在这里滚动；触底/触顶不把页面的滚动带走。 */
  max-height: min(52vh, 460px);
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: var(--sp-1);
}
.ask-intro {
  margin: 0;
  color: var(--text-secondary);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.ask-banner {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-secondary);
  font-size: var(--fs-sm);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.ask-banner--error {
  border-color: var(--border-danger);
  color: var(--danger);
  background: var(--danger-soft);
}
.ask-banner--saved {
  border-color: var(--border-subtle);
  color: var(--text-primary);
}
.ask-list,
.ask-saved-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}
.ask-q {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  min-width: 0;
}
.ask-q__prompt {
  margin: 0;
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  color: var(--text-strong);
  font-size: var(--fs-sm);
  font-weight: 600;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.ask-q__index {
  flex: none;
  min-width: 1.5em;
  color: var(--text-muted);
  font-size: var(--fs-xs);
  text-align: right;
}
.ask-text {
  width: 100%;
  min-height: 44px;
  resize: vertical;
  font-family: var(--sans);
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--text-primary);
  background: var(--bg-inset);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: var(--sp-2) var(--sp-3);
  box-sizing: border-box;
}
.ask-text:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
  border-color: var(--accent);
}
.ask-choices {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}
.ask-choice {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-secondary);
  cursor: pointer;
  line-height: 1.5;
}
.ask-choice:hover {
  border-color: var(--border-strong);
  color: var(--text-strong);
}
.ask-choice.is-selected {
  border-color: var(--accent);
  color: var(--text-strong);
  background: var(--accent-soft);
}
.ask-choice:focus-within {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.ask-choice__input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  margin: 0;
  pointer-events: none;
}
.ask-choice__dot {
  flex: none;
  width: 14px;
  height: 14px;
  border: 1px solid var(--border-strong);
  border-radius: 50%;
  background: var(--bg-surface);
  box-sizing: border-box;
}
.ask-choice.is-selected .ask-choice__dot {
  border-color: var(--accent);
  box-shadow: inset 0 0 0 4px var(--bg-surface), inset 0 0 0 14px var(--accent);
}
.ask-choice__label {
  min-width: 0;
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}
.ask-q__error {
  margin: 0;
  color: var(--danger);
  font-size: var(--fs-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.ask-saved-row {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
}
.ask-saved-answer {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-primary);
  font-size: var(--fs-sm);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
/* 「不回答」是次要动作：保留危险语义的颜色，但不做成实心主操作。 */
.ask-user-decline {
  background: none;
}
@media (max-width: 480px) {
  /* 标题栏中间列只有 ~137px：默认 14px 下 9 个汉字会折成两行，这里缩到小号保持一行。 */
  :global(.qio-modal[data-modal-id="ask-user"] .qio-modal-title) {
    font-size: var(--fs-sm);
  }
}
</style>
