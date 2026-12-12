/**
 * App 层：统一提问的自动打开与仲裁优先级（契约 §8）。
 *
 * 锁死两件事：
 * - 待答组来源与页面一致（normal→对话页）时才自动打开；
 * - 审批等中央弹窗优先：有别的中央弹窗时不打开，等它关闭后再打开（不抢层、不并排）。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createRouter, createMemoryHistory } from "vue-router";
import App from "../App.vue";
import { useQuestionsStore } from "../stores/questions";
import { useModalArbiterStore } from "../stores/modalArbiter";
import type { QuestionGroupView } from "../services/questions";

const state = vi.hoisted(() => ({
  waitForBackend: vi.fn(async () => ({ base: "http://127.0.0.1:1", token: "" })),
  fetchPendingQuestions: vi.fn(),
}));

vi.mock("../services/boot", () => ({
  waitForBackend: state.waitForBackend,
  BOOT_SLOW_MS: 10_000,
}));
vi.mock("../services/questions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../services/questions")>();
  return {
    ...actual,
    fetchPendingQuestions: state.fetchPendingQuestions,
    submitQuestionAnswers: vi.fn(),
    declineQuestionGroup: vi.fn(),
    retryQuestionContinuation: vi.fn(),
  };
});
vi.mock("../stores/events", () => ({
  useEventStore: () => ({ connect: vi.fn(), events: [], connected: false }),
}));
vi.mock("../stores/ui", () => ({ useUiStore: () => ({ load: vi.fn() }) }));
vi.mock("../stores/onboarding", () => ({
  useOnboardingStore: () => ({ load: vi.fn(), showWizard: false, closeForSession: vi.fn() }),
}));
vi.mock("../stores/security", () => ({ useSecurityStore: () => ({ load: vi.fn() }) }));
vi.mock("../services/approvalLifecycle", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../services/approvalLifecycle")>();
  return { ...actual, getPendingApprovals: vi.fn(async () => []), getApprovalHistory: vi.fn(async () => []) };
});
vi.mock("../services/api", () => ({
  api: {},
  request: vi.fn(async () => ({})),
  ApiError: class ApiError extends Error {},
}));

function group(over: Partial<QuestionGroupView> = {}): QuestionGroupView {
  return {
    questionGroupId: "qgrp_1",
    turnId: "turn_1",
    topicId: "",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "",
    questions: [{ questionId: "q1", kind: "text", prompt: "项目叫什么" }],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "",
    updatedAt: "",
    answeredAt: "",
    declinedAt: "",
    ...over,
  };
}

async function mountApp() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/", name: "conversation", component: { template: "<div />" } }],
  });
  await router.push("/");
  await router.isReady();
  const wrapper = mount(App, {
    global: { plugins: [pinia, router], stubs: { RouterView: true, NonChatApprovalEntry: true, DevTaskEntry: true } },
  });
  await flushPromises();
  return { wrapper, pinia };
}

beforeEach(() => {
  vi.clearAllMocks();
  state.fetchPendingQuestions.mockResolvedValue({ ok: true, pending: null, retryable: null, revision: 0 });
});

describe("App：统一提问自动打开", () => {
  it("待答组到达且页面一致时自动打开；被审批弹窗挡住时等它关闭", async () => {
    const { wrapper } = await mountApp();
    const questions = useQuestionsStore();
    const arbiter = useModalArbiterStore();
    expect(questions.pending).toBeNull();

    // 审批先占用中央弹窗
    expect(arbiter.open({ id: "unified-approval", kind: "approval" })).toBe(true);
    state.fetchPendingQuestions.mockResolvedValue({ ok: true, pending: group(), retryable: null, revision: 1 });
    await questions.refresh();
    await flushPromises();
    expect(questions.pending?.questionGroupId).toBe("qgrp_1");
    expect(questions.visible).toBe(false);
    expect(arbiter.isOpen("ask-user")).toBe(false);

    // 审批关闭 → 自动打开（QModal 注册到仲裁器）
    arbiter.close("unified-approval");
    await flushPromises();
    await flushPromises();
    expect(questions.visible).toBe(true);
    expect(arbiter.isOpen("ask-user")).toBe(true);

    wrapper.unmount();
  });
});
