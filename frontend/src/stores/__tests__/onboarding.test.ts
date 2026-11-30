import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useOnboardingStore } from "../onboarding";
import { api } from "../../services/api";

const baseStatus = {
  done: false,
  has_credential: false,
  has_name: false,
  has_content: false,
  wizard_seen: false,
  welcome_version: "",
  app_version: "0.1.6",
  show_wizard: true,
  hint_dismissed: false,
  required_setup_complete: false,
  can_skip_credential: false,
};

describe("onboarding store", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
  });

  it("load() 拉状态并暴露 showWizard", async () => {
    vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({ ...baseStatus });
    const store = useOnboardingStore();
    await store.load();
    expect(store.showWizard).toBe(true);
    expect(store.needsSetup).toBe(true);
  });

  it("show_wizard=false 时（本版本已展示过）不展开向导", async () => {
    vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({
      ...baseStatus,
      wizard_seen: true,
      welcome_version: "0.1.6",
      show_wizard: false,
      required_setup_complete: true,
      can_skip_credential: true,
    });
    const store = useOnboardingStore();
    await store.load();
    expect(store.showWizard).toBe(false);
  });

  it("markSeen() 只记后端状态：向导不会因为标记而自己关掉", async () => {
    vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({ ...baseStatus });
    vi.spyOn(api, "markOnboardingSeen").mockResolvedValue({
      ...baseStatus,
      wizard_seen: true,
      welcome_version: "0.1.6",
      show_wizard: false,
    });
    const store = useOnboardingStore();
    await store.load();
    await store.markSeen();
    expect(store.status?.wizard_seen).toBe(true);
    expect(store.showWizard).toBe(true);
    store.closeForSession();
    expect(store.showWizard).toBe(false);
  });

  it("saveProfile() 把 payload 原样交给 API，失败时落下 error", async () => {
    const spy = vi.spyOn(api, "saveOnboardingProfile").mockRejectedValue(new Error("boom"));
    const store = useOnboardingStore();
    await expect(store.saveProfile({ name: "小舟" })).rejects.toThrow("boom");
    expect(spy).toHaveBeenCalledWith({ name: "小舟" });
    expect(store.error).toBeTruthy();
  });

  it("setHintDismissed() 更新提示条状态", async () => {
    vi.spyOn(api, "setOnboardingHint").mockResolvedValue({
      ...baseStatus,
      hint_dismissed: true,
    });
    const store = useOnboardingStore();
    await store.setHintDismissed(true);
    expect(store.status?.hint_dismissed).toBe(true);
  });

  it("wizard_seen=true 但首次必需配置未完成：重启仍展开（#3）", async () => {
    vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({
      ...baseStatus,
      wizard_seen: true,
      welcome_version: "0.3.5",
      show_wizard: false,
      required_setup_complete: false,
      can_skip_credential: false,
    });
    const store = useOnboardingStore();
    await store.load();
    expect(store.showWizard).toBe(true);
  });

  it("首次必需配置已完成（例如已有合法模型）：show_wizard=false 就不展开", async () => {
    vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({
      ...baseStatus,
      has_credential: true,
      wizard_seen: true,
      welcome_version: "0.3.5",
      show_wizard: false,
      required_setup_complete: true,
      can_skip_credential: false,
    });
    const store = useOnboardingStore();
    await store.load();
    expect(store.showWizard).toBe(false);
  });

  it("markSeen 响应里必需配置仍未完成时不会把向导关掉", async () => {
    vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({ ...baseStatus });
    vi.spyOn(api, "markOnboardingSeen").mockResolvedValue({
      ...baseStatus,
      wizard_seen: true,
      welcome_version: "0.3.5",
      show_wizard: false,
      required_setup_complete: false,
      can_skip_credential: false,
    });
    const store = useOnboardingStore();
    await store.load();
    await store.markSeen();
    expect(store.showWizard).toBe(true);
  });
});
