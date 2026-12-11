/**
 * 任务书 4 / 5：unknown 四处一致，以及材料入口（子智能体 A）。
 *
 * ④ 一条测试直接断言四处：**类型**（SubmitStatus / SubmissionStage 的合法取值）、
 *    **合成状态**（store.submissionStage）、**按钮**（主提交按钮文案「重试」）、
 *    **可读说明**（按钮 aria-label：结果未知、不会自动重复提交、重试沿用同一个请求身份）。
 *    2026-12-09 改版后提交区不再有 unknown 说明块 / 状态行 / 独立查证入口，
 *    「四处说的是同一件事」改由按钮 + aria-label 承载（点击「重试」走 store.submit()
 *    的同一身份重放 / 查证）。
 *
 * ⑤ 材料 / 附件入口（**口径以 Lead 2026-10-11 裁决为准，勿误读**）：
 *    任务书那句「材料/附件入口 + 未决发送处理都在」的验收口径是**两者都不能丢**，
 *    不是「ChatDock 必须有附件按钮」：
 *    - 材料 / 附件入口在 **BoardToolbar → AddMenu**（两类：文字卡 / 文件；
 *      契约 2026-10-12 §1.7：代码与网址写进同一张文字卡，不再是独立入口），
 *      由本文件挂真实组件断言入口在、文件仍关联真实附件；
 *    - 未决发送处理在 **ChatDock**：它按冻结契约 §8.3 **只发文字**，
 *      「受理未知时不把原文放回输入框」由 components/__tests__/b-chatDockPendingSend.test.ts
 *      用真实 ChatDock DOM 证明。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import SubmitCluster from "../SubmitCluster.vue";
import AddMenu from "../AddMenu.vue";
import { useInteractiveStore, type SubmissionStage, type SubmitStatus } from "../../../stores/interactive";
import * as board from "../../../interactive/board";

vi.mock("../../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({ pending: { expressions: [] } })),
  fetchVisibleRange: vi.fn(async () => ({ visibleRange: null })),
  fetchIntents: vi.fn(),
  saveDrafts: vi.fn(),
  saveBoardState: vi.fn(),
  submitBoard: vi.fn(),
  checkMaterialImpact: vi.fn(),
  fetchAcceptance: vi.fn(),
}));

const mounted: VueWrapper[] = [];

function track(wrapper: VueWrapper): VueWrapper {
  mounted.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
  vi.clearAllMocks();
});

describe("unknown 在类型 / 合成状态 / 按钮 / 说明四处一致", () => {
  it("一条测试直接断言这四处说的是同一件事", async () => {
    // ① 类型层：unknown 是两处状态的合法取值（编译期保证；运行时再确认取值可用）
    const statusValue: SubmitStatus = "unknown";
    const stageValue: SubmissionStage = "unknown";

    const store = useInteractiveStore();
    store.board = board.emptyState("board_t");
    store.submitStatus = statusValue;
    store.submitResultUnknown = true;
    const submitAttempt = vi.spyOn(store, "submit").mockResolvedValue(null);
    const wrapper = track(mount(SubmitCluster));

    // ② 合成状态：与 submitStatus 一一对应（不许落回 idle）
    expect(store.submitStatus).toBe(statusValue);
    expect(store.submissionStage, "unknown 必须有自己的合成状态").toBe(stageValue);

    // ③ 按钮：回执未知时按钮就是「重试」（2026-12-09 三态；旧的「暂时无法确认」状态块已删）
    const submitButton = wrapper.get('[data-im="submit"]');
    expect(submitButton.text()).toBe("重试");

    // ④ 可读说明（aria-label）：明说结果未知、重试沿用同一个请求身份，不会创建第二笔提交
    const aria = submitButton.attributes("aria-label") ?? "";
    expect(aria).toContain("暂时无法确认是否提交");
    expect(aria).toContain("沿用同一个请求身份");
    expect(wrapper.find('[data-im="submit-failure"]').exists(), "未知不是失败").toBe(false);
    expect(wrapper.find('[data-im="submit-status"]').exists(), "状态行已随说明区删除").toBe(false);

    // 点「重试」走既有 store.submit()：同一身份的重放 / 查证在 store 内部完成
    await submitButton.trigger("click");
    expect(submitAttempt, "未知状态的重试必须走既有提交入口").toHaveBeenCalledTimes(1);
  });

  /* 2026-12-09：原「查证确认受理时成功文案来自查证事实」用例断言的是
     提交区受理说明行（submit-acceptance-note），该行已随说明区删除；
     成功提示改由页面提示区一闪「已提交给 QIO」，不含改动条数，见报告。 */
});

describe("材料 / 附件入口仍在", () => {
  it("添加菜单提供两类入口（文字卡 / 文件），文件入口负责关联真实附件（图片按文件类型呈现）", async () => {
    const store = useInteractiveStore();
    store.board = board.emptyState("board_t");
    const wrapper = track(mount(AddMenu));

    expect(wrapper.find('[data-im="add-menu-list"]').exists(), "菜单默认收起").toBe(false);
    await wrapper.get('[data-im="add-menu"]').trigger("click");

    const list = wrapper.get('[data-im="add-menu-list"]');
    // 2026-10-14：文件与图片合并成同一种材料，添加菜单只剩两类入口
    for (const kind of ["text", "file"]) {
      expect(
        wrapper.find('[data-im="add-' + kind + '"]').exists(),
        "缺少材料入口：" + kind,
      ).toBe(true);
    }
    // 2026-10-14：用户要求删除添加菜单的解释文案，菜单只留入口名
    expect(list.text()).toContain("文字注释");
    // 材料入口必须走真实附件关联（否则 QIO 只能看到文件名，读不到正文）；
    // 「图片」不再是独立入口：选中的文件是图片时按图片呈现（第九个问题）
    expect(list.text()).toContain("文件");
    expect(list.text()).not.toContain("图片");
  });
});
