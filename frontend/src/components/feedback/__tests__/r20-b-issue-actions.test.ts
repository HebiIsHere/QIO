/**
 * #5 · 全局问题动作必须落到「模型与服务 → 添加 Key」，并复用设置页定位通道。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useGlobalIssuesStore, type GlobalIssueAction } from "../../../stores/globalIssues";
import { useUiStore } from "../../../stores/ui";
import { settingsReveal } from "../../../views/settings/reveal";
import { runGlobalIssueAction } from "../issueActions";

vi.mock("../../../router", () => ({
  default: { push: vi.fn(async () => undefined) },
}));

function action(overrides: Partial<GlobalIssueAction> = {}): GlobalIssueAction {
  return {
    label: "打开凭据设置",
    kind: "settings",
    section: "models",
    revealKey: "models.key.create",
    ...overrides,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  settingsReveal.target = null;
  vi.clearAllMocks();
});

describe("#5 问题动作定位到添加 Key", () => {
  it("缺凭据动作：分区 models + 登记 models.key.create 定位请求", async () => {
    const ui = useUiStore();
    const issues = useGlobalIssuesStore();
    issues.openPanel();

    await runGlobalIssueAction(action());

    expect(ui.settingsSection).toBe("models");
    expect(issues.panelOpen).toBe(false);
    expect(settingsReveal.target?.key).toBe("models.key.create");
    expect(settingsReveal.target?.category).toBe("models");
    expect(settingsReveal.target?.token).toBeGreaterThan(0);
  });

  it("旧目标 cred/model 统一归一到 models，不再回落到常规", async () => {
    const ui = useUiStore();
    await runGlobalIssueAction(
      action({ section: "cred" as unknown as GlobalIssueAction["section"] }),
    );
    expect(ui.settingsSection).toBe("models");
    expect(settingsReveal.target?.category).toBe("models");

    await runGlobalIssueAction(
      action({ section: "model" as unknown as GlobalIssueAction["section"] }),
    );
    expect(ui.settingsSection).toBe("models");
  });

  it("同一入口再点一次：token 递增，设置页可重新定位", async () => {
    await runGlobalIssueAction(action());
    const first = settingsReveal.target?.token;
    await runGlobalIssueAction(action());
    expect(settingsReveal.target?.token).toBeGreaterThan(first ?? 0);
  });
});
