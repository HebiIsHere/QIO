/**
 * 独立验收 D5-D：提交失败原因默认可见（契约 §11.6）。
 *
 * 由独立验收子智能体 D 编写，**不修改任何产品代码**。
 *
 * 2026-12-09 界面改版：提交区说明区整块移除，失败原因改由板面上方提示区
 * （InteractiveView 的 data-im="submit-notice"）承载。断言随入口迁到页面提示区，
 * 仍然验证：不展开任何「详情」就能看到**本次请求**的真实原因，不拿上一次提交结果糊过去。
 *
 * 标注：【页面/DOM】挂载真实 InteractiveView（重型子组件与接口用验收测试的受控替身）。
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

/** 把受控 store 事实摆到「本次提交失败」并等提示区重算。 */
async function failed(
  harness: PageHarness,
  submitError: string,
  lastSubmission: SubmissionResult | null = null,
): Promise<string> {
  const store = useInteractiveStore();
  store.submitStatus = "failed";
  store.submitError = submitError;
  store.lastSubmission = lastSubmission;
  await flushPromises();
  await nextTick();
  return harness.wrapper.get('[data-im="submit-notice"]').text();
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

describe("场景 7：提交失败时页面提示区显示本次原因（§11.6）", () => {
  it("【页面/DOM】上一次提交成功、本次请求失败：提示区必须含本次原因", async () => {
    const harness = await mountPage();
    const notice = await failed(harness, "网络中断：提交请求没有到达服务端", previousSubmission(null));

    expect(notice, "提示区看不到本次提交失败的真实原因").toContain("网络中断");
    expect(notice, "提示区没有说明改动已保留").toContain("改动已保留");
  });

  it("【页面/DOM】服务端直接返回失败结果（submitError 为空）时，提示区取这份结果的真实原因", async () => {
    const harness = await mountPage();
    const store = useInteractiveStore();
    store.submitStatus = "failed";
    store.submitError = null;
    store.lastSubmission = {
      ...previousSubmission(null),
      status: "failed",
      submission: { id: "s_now", status: "failed", error: "服务端拒绝：没有可提交的内容" },
    } as SubmissionResult;
    await flushPromises();
    await nextTick();
    const notice = harness.wrapper.get('[data-im="submit-notice"]').text();
    expect(notice, "提示区没有取到服务端失败结果的真实原因").toContain("服务端拒绝");
  });

  it("【页面/DOM】上一次提交也失败过：提示区不许拿上一次的旧原因当本次原因", async () => {
    const harness = await mountPage();
    const notice = await failed(
      harness,
      "本次提交的真实原因：服务端拒绝了这次提交",
      previousSubmission("上一次提交的旧原因"),
    );

    expect(notice, "提示区没有说本次提交失败的真实原因").toContain("本次提交的真实原因");
    expect(notice, "提示区把上一次提交的旧原因当成了本次原因").not.toContain("上一次提交的旧原因");
  });
});