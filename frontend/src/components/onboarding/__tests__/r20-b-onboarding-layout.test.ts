/**
 * #2 · 小窗口里关闭引导不能命中标题栏拖动面。
 *
 * 引导层消费 A 冻结的 chromeContentBounds()：顶部 = 可见内容区顶 + 实际标题条高度；
 * 标题条高度变化（32↔70）或窗口 resize 后重新读取，inline top 必须跟着更新。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import OnboardingWizard from "../OnboardingWizard.vue";
import { api } from "../../../services/api";

const frame = vi.hoisted(() => ({ top: 60 }));

vi.mock("../../../utils/windowFrame", () => ({
  chromeContentBounds: () => ({
    left: 28,
    top: frame.top,
    right: 828,
    bottom: 628,
    width: 800,
    height: 568,
  }),
}));

const baseStatus = {
  done: false,
  has_credential: true,
  has_name: false,
  has_content: true,
  wizard_seen: true,
  welcome_version: "0.3.5",
  app_version: "0.3.5",
  show_wizard: true,
  hint_dismissed: false,
  required_setup_complete: true,
  can_skip_credential: true,
};

function mountWizard() {
  vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({ ...baseStatus });
  vi.spyOn(api, "markOnboardingSeen").mockResolvedValue({
    ...baseStatus,
    wizard_seen: true,
  });
  vi.spyOn(api, "suggestFollowUps").mockResolvedValue({ questions: [] });
  vi.spyOn(api, "listProviders").mockResolvedValue({ providers: [], model_note: "" });
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(OnboardingWizard, { global: { plugins: [pinia] } });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.restoreAllMocks();
  frame.top = 60;
  localStorage.clear();
});

describe("#2 引导层避让标题条", () => {
  it("顶部从标题条实际底边开始（不再按整个窗口内容面居中）", async () => {
    const w = mountWizard();
    await flushPromises();
    const layer = w.find(".onboarding");
    expect((layer.element as HTMLElement).style.top).toBe("60px");
    // 关闭键在卡片内，卡片又从标题条下方开始：上缘不再落进拖动面
    expect(w.find(".onboarding-close").exists()).toBe(true);
    expect(w.find(".onboarding-card").exists()).toBe(true);
    w.unmount();
  });

  it("标题条高度变化 / 窗口 resize 后重新读取边界", async () => {
    const w = mountWizard();
    await flushPromises();
    frame.top = 98; // 对话/互动路由把 --titlebar-height 调到 70 后的边界
    window.dispatchEvent(new Event("resize"));
    await nextTick();
    expect((w.find(".onboarding").element as HTMLElement).style.top).toBe("98px");
    w.unmount();
  });

  it("卡片限高、正文可滚动、步骤与底部动作留在卡片内", () => {
    // jsdom 不展开 scoped CSS：直接锁组件源码里的布局契约
    const source = readFileSync(
      resolve(process.cwd(), "src/components/onboarding/OnboardingWizard.vue"),
      "utf8",
    );
    expect(source).toMatch(/\.onboarding-card \{[^}]*max-height:\s*100%/);
    expect(source).toMatch(/\.onboarding-card \{[^}]*min-height:\s*0/);
    expect(source).toMatch(/\.onboarding-card \{[^}]*overflow:\s*hidden/);
    expect(source).toMatch(/\.onboarding-body \{[^}]*min-height:\s*0/);
    expect(source).toMatch(/\.onboarding-body \{[^}]*overflow-y:\s*auto/);
    expect(source).toMatch(/\.onboarding-steps \{/);
    expect(source).toMatch(/\.onboarding-actions \{/);
  });
});
