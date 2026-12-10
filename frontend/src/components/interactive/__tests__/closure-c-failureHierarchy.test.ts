/**
 * 失败文案层级 + 可达重试入口（C 本轮，实机验收点 4）。
 *
 * 触发（实测，亮色 1440×900）：默认失败区把底层原文整条铺出来，里面带
 * `/api/interactive/boards/board_default/submissions -> 500: …`。
 *
 * 2026-12-09 界面改版：提交区说明区整块移除，失败原因改由板面上方提示区
 * （InteractiveView 的 data-im="submit-notice"）承载；「触发」里那层人话化仍由
 * humanizeFailure 负责，断言随入口迁到页面提示区。
 * 旧「保存前的影响预判没完成」在那里的**原位**重试入口（submit-recheck）已删除，
 * 预判失败后的重试入口改在页面影响确认层（ImpactConfirmLayer 的 impact-confirm-retry，
 * 已有 i2v2 / q46 用例覆盖），因此这里不再断言提交区内的入口。
 *
 * 标注：【页面/DOM】挂载真实 InteractiveView；【模拟】受控 store 状态 + 页面级受控接口。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  mountInteractivePage,
  resetServices,
  settlePage,
  stubServices,
  type PageHarness,
} from "../../../views/__tests__/acceptance-i2v2-page-harness";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyBoardState } from "../../../interactive/types";
import SubmitCluster from "../SubmitCluster.vue";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";

let page: PageHarness | null = null;

async function mountPage(): Promise<PageHarness> {
  const harness = mountInteractivePage(emptyBoardState("board_t"));
  page = harness;
  await settlePage(harness.wrapper);
  return harness;
}

async function failedWith(error: string): Promise<PageHarness> {
  const harness = await mountPage();
  const store = useInteractiveStore();
  store.submitStatus = "failed";
  store.submitError = error;
  store.saveStatus = "saved";
  await flushPromises();
  await nextTick();
  return harness;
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

describe("默认区只说一句人话，完整原文仍在提示区", () => {
  it("接口路径与状态码前缀不出现在界面上", async () => {
    const harness = await failedWith(
      "/api/interactive/boards/board_t/submissions -> 500: 服务端处理这次提交时出错了",
    );
    const notice = harness.wrapper.get('[data-im="submit-notice"]').text();
    expect(notice).toContain("服务端处理这次提交时出错了");
    expect(notice).not.toContain("/api/");
    expect(notice).not.toContain("500");
    expect(notice).toContain("提交没有成功");
  });

  it("长原文在提示区仍然完整（上一轮验收要求），但已去掉实现用语", async () => {
    const long = "网络中断：" + "这是一段很长的失败原因说明。".repeat(30);
    const harness = await failedWith(long);
    const notice = harness.wrapper.get('[data-im="submit-notice"]').text();
    expect(notice).toContain(long);
    expect(notice).not.toContain("/api/");
  });

  it("重复包裹合成一句：同一个说明不再出现两次", async () => {
    const harness = await failedWith(
      "保存前的影响预判没有完成，本次未提交（这次保存前的影响预判没有完成，保存已暂停（磁盘写满））",
    );
    const notice = harness.wrapper.get('[data-im="submit-notice"]').text();
    expect(notice).toContain("保存前的影响预判没有完成；磁盘写满");
    expect(
      notice.split("保存前的影响预判没有完成").length - 1,
      "同一个说明在提示区出现了两次",
    ).toBe(1);
  });

  it("重试按钮依然可用（失败后原位「重试」）", async () => {
    // 提交按钮在 BoardToolbar 里（页面级替身把工具栏替换掉了），这条仍挂真实 SubmitCluster。
    setActivePinia(createPinia());
    const store = useInteractiveStore();
    store.board = emptyBoardState("board_t");
    store.submitStatus = "failed";
    store.submitError = "网络中断";
    store.saveStatus = "saved";
    const cluster = mount(SubmitCluster);
    try {
      const button = cluster.get('[data-im="submit"]');
      expect(button.attributes("disabled")).toBeUndefined();
      expect(button.text()).toContain("重试");
    } finally {
      cluster.unmount();
    }
  });
});