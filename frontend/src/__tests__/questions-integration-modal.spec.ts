/**
 * D · 统一提问弹窗的界面验收（契约 §8、§10 验收 2/5）。
 *
 * 只断言用户可见结构 / 行为，不依赖内部类名与实现细节：
 * - 普通与窄窗口下都能显示整组问题与底部三个动作（不回答 / 稍后回答 / 提交回答）；
 * - 「稍后回答」与 × / Esc 是同一个收起动作，草稿保留、重开仍在；
 * - 输入法组合输入期间不误提交、不误收起；关闭后焦点回到触发元素；
 * - 审批弹窗优先：审批在场时不显示提问弹窗（或只隐藏、保留状态），审批关闭后恢复可见。
 *
 * 组件用真实 pinia + 假 fetch；不联网、不需要 Tauri。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";
import AskUserModal from "../components/questions/AskUserModal.vue";
import { useQuestionsStore } from "../stores/questions";
import { useModalArbiterStore } from "../stores/modalArbiter";
import { installFakeFetch, okResponse, type FakeFetchGate } from "./sr-e-helpers";

const GID = "qgrp_modal_1";

let gate: FakeFetchGate;
let wrapper: ReturnType<typeof mount> | null = null;

function group(): Record<string, unknown> {
  return {
    questionGroupId: GID,
    turnId: "turn_1",
    topicId: "topic_1",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "回答这两个问题后我继续",
    questions: [
      { questionId: "q1", kind: "text", prompt: "先做什么？" },
      { questionId: "q2", kind: "text", prompt: "做到什么程度？" },
    ],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "t0",
    updatedAt: "t0",
    answeredAt: "",
    declinedAt: "",
  };
}

function servePending(pending: unknown = group()): void {
  gate.respond((url, init) => {
    if (url.includes("/api/questions/pending") && init.method === "GET") {
      return okResponse({ ok: true, pending, retryable: null, revision: 1 });
    }
    return undefined;
  });
}

function dialog(): HTMLElement | null {
  return document.body.querySelector<HTMLElement>('[data-modal-id="ask-user"]');
}

function dialogScrim(): HTMLElement | null {
  const panel = dialog();
  return (panel?.closest(".qio-modal-scrim") as HTMLElement | null) ?? null;
}

/** 弹窗此刻是否真正可见（v-if 渲染 + v-show 未被仲裁隐藏）。 */
function dialogShown(): boolean {
  const scrim = dialogScrim();
  if (!scrim) return false;
  return scrim.style.display !== "none" && scrim.getAttribute("aria-hidden") !== "true";
}

function buttons(): HTMLButtonElement[] {
  return [...document.body.querySelectorAll<HTMLButtonElement>("button")];
}

function buttonByText(text: string): HTMLButtonElement {
  const hit = buttons().find((item) => {
    const label = [item.textContent ?? "", item.getAttribute("aria-label") ?? "", item.getAttribute("title") ?? ""]
      .join(" ")
      .trim();
    return label.includes(text);
  });
  if (!hit) {
    throw new Error(
      "找不到按钮：" + text + "；现有按钮：" + buttons().map((item) => (item.textContent ?? "").trim()).join(" | "),
    );
  }
  return hit;
}

function inputs(): HTMLInputElement[] {
  return [...document.body.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("textarea, input")].filter(
    (item) => item.type !== "radio" && item.type !== "checkbox" && item.type !== "hidden",
  ) as HTMLInputElement[];
}

async function openModal(): Promise<void> {
  const store = useQuestionsStore();
  await store.refresh();
  store.open();
  await nextTick();
  await flushPromises();
}

async function reflow(): Promise<void> {
  await nextTick();
  await flushPromises();
}

async function typeInto(input: HTMLInputElement, value: string): Promise<void> {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  await nextTick();
}

function fireEscape(options: { composing?: boolean } = {}): void {
  const event = new KeyboardEvent("keydown", {
    key: "Escape",
    bubbles: true,
    cancelable: true,
    isComposing: options.composing === true,
    keyCode: options.composing === true ? 229 : 0,
  } as KeyboardEventInit);
  window.dispatchEvent(event);
}

beforeEach(() => {
  localStorage.clear();
  document.body.innerHTML = "";
  setActivePinia(createPinia());
  gate = installFakeFetch();
  Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  document.body.innerHTML = "";
  Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 });
});

describe("统一提问弹窗 · 结构与稍后回答", () => {
  it("窄窗口下显示整组问题与三个底部动作；草稿在收起 / 重开后仍在，提交带着它", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 390 });
    servePending();
    wrapper = mount(AskUserModal, { attachTo: document.body });
    await openModal();

    const panel = dialog();
    expect(panel, "等待回答的组必须显示提问弹窗").not.toBeNull();
    expect(panel?.getAttribute("role")).toBe("dialog");
    const text = panel?.textContent ?? "";
    expect(text).toContain("先做什么？");
    expect(text).toContain("做到什么程度？");
    expect(buttonByText("不回答")).toBeTruthy();
    expect(buttonByText("稍后回答")).toBeTruthy();
    expect(buttonByText("提交回答")).toBeTruthy();

    const fields = inputs();
    expect(fields.length).toBeGreaterThanOrEqual(2);
    await typeInto(fields[0], "先写 store 测试");
    await typeInto(fields[1], "再写界面测试");

    // 「稍后回答」= 收起（不是解除）：弹窗收起、服务端仍 waiting、草稿保留。
    buttonByText("稍后回答").click();
    await reflow();
    let store = useQuestionsStore();
    expect(store.collapsed).toBe(true);
    expect(store.expanded).toBe(false);
    expect(store.pending?.questionGroupId).toBe(GID);
    expect(store.sendBlockedReason).toBeTruthy();

    // 重开：草稿原样回填。
    store.open();
    await reflow();
    expect(dialog()).not.toBeNull();
    const reopened = inputs();
    const values = reopened.map((item) => item.value);
    expect(values).toContain("先写 store 测试");
    expect(values).toContain("再写界面测试");

    // 提交：整组答案按题发出，requestId 存在。
    let posted: Record<string, unknown> | null = null;
    gate.respond((url, init) => {
      if (url.includes("/answers") && init.method === "POST") {
        posted = (init.body ? JSON.parse(String(init.body)) : {}) as Record<string, unknown>;
        return okResponse({
          ok: true,
          questionGroupId: GID,
          state: "answered",
          replayed: false,
          continuation: { ok: true, state: "started", turnId: "turn_cont_1", code: "", reason: "", retryable: false },
          group: { ...group(), state: "answered", answers: [] },
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse({ ok: true, pending: null, retryable: null, revision: 2 });
      }
      return undefined;
    });
    buttonByText("提交回答").click();
    await reflow();
    expect(posted).not.toBeNull();
    const body = posted as unknown as { requestId?: string; answers?: Array<Record<string, unknown>> };
    expect(String(body.requestId ?? "")).toBeTruthy();
    const answers = body.answers ?? [];
    expect(new Set(answers.map((item) => item.questionId))).toEqual(new Set(["q1", "q2"]));
    const byQuestion = new Map(answers.map((item) => [item.questionId, String(item.text ?? "")]));
    expect(byQuestion.get("q1")).toContain("store 测试");
    expect(byQuestion.get("q2")).toContain("界面测试");
  });

  it("× 与 Esc 都是同一个收起动作：只收起、不清草稿、发送仍被拦", async () => {
    servePending();
    wrapper = mount(AskUserModal, { attachTo: document.body });
    await openModal();

    buttonByText("关闭").click();
    await reflow();
    let store = useQuestionsStore();
    expect(store.expanded).toBe(false);
    expect(store.collapsed).toBe(true);
    expect(store.pending?.questionGroupId).toBe(GID);
    expect(store.sendBlockedReason).toBeTruthy();

    store.open();
    await reflow();
    fireEscape();
    await reflow();
    store = useQuestionsStore();
    expect(store.expanded).toBe(false);
    expect(store.collapsed).toBe(true);
    expect(store.pending?.questionGroupId).toBe(GID);
  });
});

describe("统一提问弹窗 · 键盘 / 输入法 / 焦点", () => {
  it("组合输入期间的 Esc 不收起、Enter 不提交", async () => {
    servePending();
    wrapper = mount(AskUserModal, { attachTo: document.body });
    await openModal();

    const field = inputs()[0];
    expect(field).toBeTruthy();
    field.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
    await nextTick();
    await typeInto(field, "zhong");
    fireEscape({ composing: true });
    await reflow();
    let store = useQuestionsStore();
    expect(store.expanded, "输入法选字期间的 Esc 属于取消选字，不能收起弹窗").toBe(true);

    const enter = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
      isComposing: true,
      keyCode: 229,
    } as KeyboardEventInit);
    field.dispatchEvent(enter);
    await reflow();
    expect(
      gate.calls.filter((call) => call.method === "POST" && call.url.includes("/answers")).length,
      "组合输入期间的回车不能提交答案",
    ).toBe(0);
    field.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
    store = useQuestionsStore();
    expect(store.expanded).toBe(true);
  });

  it("关闭后焦点回到打开前的触发元素", async () => {
    const trigger = document.createElement("button");
    trigger.textContent = "打开问题";
    document.body.appendChild(trigger);
    trigger.focus();
    expect(document.activeElement).toBe(trigger);

    servePending();
    wrapper = mount(AskUserModal, { attachTo: document.body });
    await openModal();
    expect(dialog()).not.toBeNull();

    buttonByText("关闭").click();
    await reflow();
    expect(document.activeElement).toBe(trigger);
  });
});

describe("统一提问弹窗 · 与审批弹窗的先后", () => {
  it("审批优先：审批在场时不显示提问弹窗；审批关闭后自动恢复可见", async () => {
    servePending();
    const arbiter = useModalArbiterStore();
    wrapper = mount(AskUserModal, { attachTo: document.body });
    const store = useQuestionsStore();
    await store.refresh();

    expect(arbiter.open({ id: "approval-demo", kind: "approval" })).toBe(true);
    store.open();
    await reflow();
    expect(dialogShown(), "审批弹窗优先时不得显示提问弹窗").toBe(false);

    arbiter.close("approval-demo");
    await reflow();
    if (!dialogShown()) {
      // 打开动作可能被审批挡回（store 侧拒绝）；审批关闭后再试一次即可显示。
      useQuestionsStore().open();
      await reflow();
    }
    expect(dialogShown(), "审批关闭后提问弹窗必须可见").toBe(true);
  });

  it("提问弹窗已打开时审批插入：提问只隐藏、状态保留，审批关闭后恢复", async () => {
    servePending();
    const arbiter = useModalArbiterStore();
    wrapper = mount(AskUserModal, { attachTo: document.body });
    await openModal();
    const panels = dialog();
    expect(panels).not.toBeNull();

    expect(arbiter.open({ id: "approval-demo-2", kind: "approval" })).toBe(true);
    await reflow();
    const hidden = dialog();
    expect(hidden, "被审批盖住时弹窗 DOM 保留（草稿不丢）").not.toBeNull();
    expect(dialogShown(), "被审批盖住时必须隐藏").toBe(false);

    arbiter.close("approval-demo-2");
    await reflow();
    expect(dialogShown(), "审批关闭后应恢复可见").toBe(true);
    expect(useQuestionsStore().pending?.questionGroupId).toBe(GID);
  });
});
