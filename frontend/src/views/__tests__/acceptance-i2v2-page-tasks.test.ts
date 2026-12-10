/**
 * D 组独立验收 · F03：批量入口（页面级）。
 *
 * 用户可见契约（任务书 F03 / 流程 4）：批量入口必须接到真实界面；集成后的实现是
 * 「意图层的批量栏」——勾选显式 ids 后走 batchConfirmIntents，不伪造第二套批量状态。
 *
 * 2026-12-08 用户定稿「任务入口下线」后：HUD「任务」入口、v2/TaskCenterPanel 与提交区
 * 「打开批量审批」都已从互动页移除；任务入口面板 / 任务控制（暂停 / 继续 / 取消）用例
 * 随入口一起删除（历史见 git）。页面级任务面板不再存在，批量确认只剩意图层一条路径。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { IntentViewWithDisplay } from "../../components/interactive/v2/intentDisplay";
import {
  mountInteractivePage,
  resetServices,
  settlePage,
  stubServices,
  type PageHarness,
} from "./acceptance-i2v2-page-harness";

const STAMP = "2026-10-25T00:00:00.000Z";

function view(intentId: string, status: string, title: string): IntentViewWithDisplay {
  return {
    intent_id: intentId,
    board_id: "board_t",
    version: 1,
    status,
    title,
    goal: "目标",
    expected: "预期",
    scope: { read_card_ids: [], allowed_actions: [] },
    depends_on: [],
    conflicts_with: [],
    authorization_valid: true,
    operations_summary: { applied: 0, pending: 1 },
    created_at: STAMP,
    updated_at: STAMP,
  } as unknown as IntentViewWithDisplay;
}

let harness: PageHarness | null = null;

beforeEach(() => {
  resetServices();
});

afterEach(() => {
  try {
    harness?.wrapper.unmount();
  } catch {
    /* 已经卸载 */
  }
  harness = null;
  resetServices();
  document.body.innerHTML = "";
});

describe("F03 批量入口：同批确认接到意图层批量栏", () => {
  it("两条待确认意图：意图层批量栏可用，确认只提交显式勾选的 ids", async () => {
    const services = stubServices();
    services.fetchIntentViews.mockResolvedValue({
      available: true,
      source: "service",
      intents: [view("a", "proposed", "意图甲"), view("b", "proposed", "意图乙")],
      batch_confirm: { min: 2, eligible_ids: ["a", "b"], available: true },
    } as never);
    services.batchConfirmIntents.mockResolvedValue({
      batch: true,
      results: [
        { intent_id: "a", ok: true, status: "approved", turn_id: "turn_1" },
        { intent_id: "b", ok: true, status: "approved", turn_id: "turn_2" },
      ],
    } as never);

    harness = mountInteractivePage();
    await settlePage(harness.wrapper);
    // B2：批量入口不常驻（只在选中/勾选卡片的工具栏里出现）
    expect(harness!.wrapper.find('[data-im="intent-batch-bar"]').exists(), "批量条不再常驻").toBe(false);
    for (const id of ["a", "b"]) {
      const card = harness!.wrapper.findAll('[data-im="virtual-intent"]').find((item) => item.attributes("data-intent-id") === id);
      await card!.find('[data-im="intent-check"]').setValue(true);
    }
    await settlePage(harness!.wrapper);
    await harness!.wrapper.get('[data-im="intent-batch-confirm"]').trigger("click");
    await settlePage(harness!.wrapper);
    expect(services.batchConfirmIntents).toHaveBeenCalledWith("board_t", ["a", "b"]);
  });
});