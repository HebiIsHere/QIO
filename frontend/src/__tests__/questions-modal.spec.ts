/**
 * 统一提问弹窗（契约 §8）的定向验收：
 * - 混排题型（text/choice）渲染、逐题错误提示；
 * - 正文滚动容器与底部动作分区（底部动作永远在滚动区外）；
 * - × / Esc / 「稍后回答」是同一个收起动作；
 * - 输入法：组字中的 Enter 不提交；Ctrl+Enter 提交；
 * - 不抢首屏输入焦点；
 * - 窄窗口结构：三个动作仍在同一动作组里可见可点。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import AskUserModal from "../components/questions/AskUserModal.vue";
import { useQuestionsStore } from "../stores/questions";
import type { QuestionGroupView } from "../services/questions";

const mocks = vi.hoisted(() => ({
  fetchPendingQuestions: vi.fn(),
  submitQuestionAnswers: vi.fn(),
  declineQuestionGroup: vi.fn(),
  retryQuestionContinuation: vi.fn(),
}));

vi.mock("../services/questions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../services/questions")>();
  return { ...actual, ...mocks };
});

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
    questions: [
      { questionId: "q1", kind: "text", prompt: "项目叫什么", placeholder: "例如 QIO" },
      {
        questionId: "q2",
        kind: "choice",
        prompt: "节奏",
        options: [
          { optionId: "o1", label: "快" },
          { optionId: "o2", label: "慢" },
        ],
      },
    ],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "2026-12-12T00:00:00Z",
    updatedAt: "2026-12-12T00:00:00Z",
    answeredAt: "",
    declinedAt: "",
    ...over,
  };
}

async function flush(): Promise<void> {
  await nextTick();
  await nextTick();
}

function mountModal(): { wrapper: ReturnType<typeof mount>; store: ReturnType<typeof useQuestionsStore> } {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useQuestionsStore();
  store.pending = group();
  store.open();
  const wrapper = mount(AskUserModal, {
    global: { plugins: [pinia] },
    attachTo: document.body,
  });
  return { wrapper, store };
}

function dialog(): HTMLElement | null {
  return document.querySelector('[data-modal-id="ask-user"]');
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.fetchPendingQuestions.mockResolvedValue({
    ok: true,
    pending: null,
    retryable: null,
    revision: 1,
  });
  mocks.submitQuestionAnswers.mockResolvedValue({
    ok: true,
    questionGroupId: "qgrp_1",
    state: "answered",
    replayed: false,
    continuation: { ok: true, state: "started", turnId: "turn_2", code: "", reason: "", retryable: false },
    group: group({ state: "answered" }),
  });
});

afterEach(() => {
  document.body.innerHTML = "";
});

describe("AskUserModal 结构", () => {
  it("混排题型：填空是 textarea、单选是 radiogroup；标题居中走 QModal", async () => {
    const { wrapper } = mountModal();
    await flush();
    const panel = dialog();
    expect(panel).not.toBeNull();
    expect(document.querySelectorAll('[role="dialog"]').length).toBe(1);
    expect(panel!.querySelector(".qio-modal-title")?.textContent?.trim()).toBe("需要你补充一点信息");
    expect(panel!.querySelectorAll("textarea.ask-text").length).toBe(1);
    expect(panel!.querySelectorAll('input[type="radio"]').length).toBe(2);
    const choice = panel!.querySelector('[role="radiogroup"]');
    expect(choice).not.toBeNull();
    expect(choice!.getAttribute("aria-labelledby")).toBe("ask-user-prompt-1");
    expect(panel!.querySelectorAll('[data-test="ask-user-submit"]').length).toBe(1);
    wrapper.unmount();
  });

  it("底部三个动作在正文滚动区之外，始终可见", async () => {
    const { wrapper } = mountModal();
    await flush();
    const panel = dialog()!;
    const scrollBody = panel.querySelector(".ask-user");
    const actions = panel.querySelector(".qio-modal-actions");
    expect(scrollBody).not.toBeNull();
    expect(actions).not.toBeNull();
    // 滚动容器不包含动作区：题目再多滚动也滚不到按钮
    expect(scrollBody!.contains(actions!)).toBe(false);
    expect(actions!.querySelectorAll("button").length).toBe(3);
    const labels = [...actions!.querySelectorAll("button")].map((b) => b.textContent?.trim());
    expect(labels).toEqual(["不回答", "稍后回答", "提交回答"]);
    wrapper.unmount();
  });

  it("逐题错误显示在对应题目下（服务端 400 的 message 原文）", async () => {
    const { wrapper, store } = mountModal();
    await flush();
    store.errors = { q1: "这一题需要填写" };
    await flush();
    const row = dialog()!.querySelector('[data-test="ask-user-error-q1"]');
    expect(row?.textContent?.trim()).toBe("这一题需要填写");
    expect(dialog()!.querySelectorAll('[data-test="ask-user-error-q2"]').length).toBe(0);
    wrapper.unmount();
  });

  it("不抢首屏输入框焦点：打开后焦点不在 textarea", async () => {
    const { wrapper } = mountModal();
    await flush();
    const active = document.activeElement as HTMLElement | null;
    expect(active?.tagName).not.toBe("TEXTAREA");
    expect(active?.getAttribute("data-modal-id")).toBe("ask-user");
    wrapper.unmount();
  });
});

describe("AskUserModal 收起与键盘", () => {
  it("× / Esc / 稍后回答 是同一个 collapse（dismissedGroupId 一致，不发请求）", async () => {
    const { wrapper, store } = mountModal();
    await flush();

    (document.querySelector('.qio-modal-head__slot--end button') as HTMLButtonElement).click();
    await flush();
    expect(store.visible).toBe(false);
    expect(store.collapsed).toBe(true);
    expect(store.dismissedGroupId).toBe("qgrp_1");

    store.open();
    await flush();
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flush();
    expect(store.visible).toBe(false);
    expect(store.dismissedGroupId).toBe("qgrp_1");

    store.open();
    await flush();
    (document.querySelector('[data-test="ask-user-later"]') as HTMLButtonElement).click();
    await flush();
    expect(store.visible).toBe(false);
    expect(store.dismissedGroupId).toBe("qgrp_1");

    expect(mocks.submitQuestionAnswers).not.toHaveBeenCalled();
    expect(mocks.declineQuestionGroup).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("输入法组字中的 Enter 不提交；Ctrl+Enter 提交", async () => {
    const { wrapper } = mountModal();
    await flush();
    const textarea = document.querySelector("textarea.ask-text") as HTMLTextAreaElement;
    textarea.value = "QIO";
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
    await flush();

    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true }));
    await flush();
    expect(mocks.submitQuestionAnswers).not.toHaveBeenCalled();

    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", ctrlKey: true, bubbles: true }));
    await flush();
    expect(mocks.submitQuestionAnswers).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("窄窗口结构：三个动作仍在动作组里（不被折叠/隐藏）", async () => {
    const defineWidth = Object.getOwnPropertyDescriptor(window, "innerWidth");
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 390 });
    const { wrapper } = mountModal();
    await flush();
    const actions = dialog()!.querySelector(".qio-modal-actions")!;
    expect(actions.querySelectorAll("button").length).toBe(3);
    for (const label of ["不回答", "稍后回答", "提交回答"]) {
      expect(actions.textContent).toContain(label);
    }
    expect(actions.className).toContain("qio-modal-actions");
    wrapper.unmount();
    if (defineWidth) Object.defineProperty(window, "innerWidth", defineWidth);
  });
});
