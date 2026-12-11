/**
 * 独立验收 D2-D：提交失败默认区必须说**本次**的事实（契约 §11.6）。
 *
 * 由独立验收子智能体 D2 编写，**不修改任何产品代码**。
 *
 * 2026-12-09 界面改版：提交区说明区整块移除，失败原因改由板面上方提示区
 * （InteractiveView 的 data-im="submit-notice"）承载。D2 的反例 1（板面保存也失败时
 * 不许声称「已保存的板面…都保留」、要说清还没存到服务器）里的「保留情况」那一句
 * 已随说明区按设计删除（提示区只留一句人话）；提交本身不丢数据，因此这条按**已删主题**
 * 处理并写进报告，反例 2 / 3 迁到页面提示区继续守：
 * 2. 很长的失败原因要完整出现在默认区（不截断），且不出现实现用语；
 * 3. 重试成功之后，上一次失败的原因不许继续留在默认区。
 *
 * 标注：【页面/DOM】挂载真实 InteractiveView；【模拟】受控 store 状态 + 页面级受控接口。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushPromises } from "@vue/test-utils";
import { nextTick } from "vue";
import {
  mountInteractivePage,
  resetServices,
  settlePage,
  stubServices,
  type PageHarness,
} from "../../../views/__tests__/acceptance-i2v2-page-harness";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyBoardState, type SubmissionResult } from "../../../interactive/types";

function previousSubmission(error: string | null): SubmissionResult {
  return {
    status: error ? "failed" : "succeeded",
    submission: { id: "sub_old", error: error ?? undefined },
    delivery: { delivered: false, reason: "" },
    expressions: [],
    checkedCleared: [],
    before: {},
    after: {},
    baseline: {},
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true, notVisibleCount: 0 },
  } as unknown as SubmissionResult;
}

let page: PageHarness | null = null;

async function mountPage(): Promise<PageHarness> {
  const harness = mountInteractivePage(emptyBoardState("board_default"));
  page = harness;
  await settlePage(harness.wrapper);
  return harness;
}

async function settleNotice(): Promise<void> {
  await flushPromises();
  await nextTick();
}

beforeEach(() => {
  stubServices();
  localStorage.clear();
  document.body.innerHTML = "";
});

afterEach(() => {
  try {
    page?.wrapper.unmount();
  } catch {
    /* 已经卸载 */
  }
  page = null;
  resetServices();
  document.body.innerHTML = "";
});

describe("D2 反例：提交失败默认区按本次事实证明（§11.6）", () => {
  it("【页面/DOM】很长的失败原因：提示区完整显示（不截断），也不出现接口路径", async () => {
    const harness = await mountPage();
    const tail = "长原因的结尾标记-D2";
    const longReason =
      "网络中断：提交请求没有到达服务端，浏览器报告 TypeError: Failed to fetch；" + "补充说明".repeat(30) + tail;
    const store = useInteractiveStore();
    store.submitStatus = "failed";
    store.submitError = longReason;
    store.lastSubmission = previousSubmission("上一次提交的旧原因");
    await settleNotice();

    const notice = harness.wrapper.get('[data-im="submit-notice"]').text();
    expect(notice, "提示区没有完整显示这次的长原因（结尾被截掉了）").toContain(tail);
    expect(notice, "提示区把上一次提交的旧原因当成了本次原因").not.toContain("上一次提交的旧原因");
    expect(notice, "提示区出现了接口路径这类实现说明").not.toContain("/api/");
  });

  it("【页面/DOM】重试成功之后：提示区不许继续显示上一次失败的原因", async () => {
    const harness = await mountPage();
    const store = useInteractiveStore();
    store.submitStatus = "failed";
    store.submitError = "上一次失败的原因-D2";
    await settleNotice();
    expect(
      harness.wrapper.find('[data-im="submit-notice"]').exists(),
      "失败时提示区没有失败说明",
    ).toBe(true);

    store.submitStatus = "succeeded";
    store.submitError = null;
    store.lastSubmission = previousSubmission(null);
    await settleNotice();
    expect(
      harness.wrapper.find('[data-im="submit-notice"]').exists(),
      "重试成功之后失败说明还留在提示区",
    ).toBe(false);
    expect(harness.wrapper.text(), "重试成功之后还在显示上一次失败的原因").not.toContain("上一次失败的原因-D2");
  });
});