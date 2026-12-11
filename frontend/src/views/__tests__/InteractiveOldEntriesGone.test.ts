/**
 * 互动页旧重叠入口的回归守卫。
 *
 * 2026-10-26（合并后清理 · C2）：旧批量托盘 / 旧状态浮层 / 旧工作台 / 旧影响确认框
 * 与旧对话窗都已删除（能力由 v2 的 IntentLayer / ImpactConfirmLayer /
 * InteractiveConversation 承接）。
 * 2026-12-08：任务入口与 v2/TaskCenterPanel 也从互动页下线（用户要求），事项回到输入框左上方
 * 由 InteractiveConversation → ComposerEntries 承担；这里改为断言**当前页面的真实组成**：
 * 执行记录、统一审批、虚拟意图层仍在，且页面不再引用任何已删除的旧组件。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const view = readFileSync(resolve(process.cwd(), "src/views/InteractiveView.vue"), "utf8");

describe("互动页入口组成", () => {
  it("执行记录、统一审批、虚拟意图层与会话仍由真实组件承担", () => {
    expect(view).toContain("ExecutionRecordPanel");
    expect(view).toContain("UnifiedApprovalLayer");
    expect(view).toContain("IntentLayer");
    expect(view).toContain("InteractiveConversation");
    // 任务入口与 TaskCenterPanel 已于 2026-12-08 从互动页下线；事项由 InteractiveConversation
    // 内部渲染的 ComposerEntries 承担（不在页面壳源码里直接出现）。
  });

  it("不再引用已删除的旧组件（旧托盘 / 旧状态浮层 / 旧工作台 / 旧影响确认框）", () => {
    for (const component of [
      "IntentBatchTray",
      "IntentStatusPopover",
      "IntentWorkbench",
      "ImpactConfirmDialog",
      "ChatDock",
      "BoardSearchPanel",
    ]) {
      expect(view, component).not.toContain(component);
    }
    expect(view).not.toContain('data-im="workbench-entry"');
  });
});
