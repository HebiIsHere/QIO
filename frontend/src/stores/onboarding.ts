/**
 * 首次引导（欢迎页）状态。
 *
 * `show_wizard` 由后端判定，且**不再只看欢迎页是否展示过**：
 * - 真正首次启动 / 本版本还没展示过欢迎页 → 展开一次；
 * - 首次必需配置（可用模型 / 真实内容 / 已完成）没做完 → 即使 wizard_seen=true，
 *   重启后仍要展开（中途退出不能永久跳过）。
 * 向导打开时调 `markSeen()` 只记录「欢迎页见过」，不覆盖必需配置状态。
 */
import { defineStore } from "pinia";
import {
  api,
  type OnboardingProfilePayload,
  type OnboardingStatus,
  type OnboardingSubmitPayload,
} from "../services/api";

/** 首次必需配置是否完成；旧后端没这个字段时退回「有内容/已完成」的既有语义。 */
function requiredSetupComplete(status: OnboardingStatus): boolean {
  if (typeof status.required_setup_complete === "boolean") {
    return status.required_setup_complete;
  }
  return Boolean(status.has_content) || Boolean(status.done);
}

/**
 * 重启后是否展开向导：后端 show_wizard 为准，同时兜住「配置未完成」——
 * 不能让 wizard_seen 永久压过首次必需配置。
 *
 * 旧后端没有 required_setup_complete 字段时仍以 show_wizard 为准（不做未知推断）；
 * 新后端会显式给出该字段，此时即使 show_wizard=false、只要必需配置没完成也要展开。
 */
function wantsWizard(status: OnboardingStatus): boolean {
  if (typeof status.required_setup_complete !== "boolean") {
    return Boolean(status.show_wizard);
  }
  return Boolean(status.show_wizard) || !requiredSetupComplete(status);
}

export const useOnboardingStore = defineStore("onboarding", {
  state: () => ({
    status: null as OnboardingStatus | null,
    loaded: false,
    saving: false,
    error: "",
    /**
     * 本轮会话里向导是否打开 / 是否被关掉。
     *
     * 为什么要和 `status.show_wizard` 分开：向导一打开就调 `markSeen()`，后端随后返回
     * `show_wizard=false`；如果直接用后端字段做 `v-if`，向导会在打开的一瞬间把自己关掉。
     * 所以展开决策只在 `load()` 时做一次（`decided`），之后由 `opened` / `dismissed` 决定。
     */
    opened: false,
    decided: false,
    dismissed: false,
  }),
  getters: {
    showWizard: (state): boolean => state.opened && !state.dismissed,
    needsSetup: (state): boolean => !state.status?.done,
    hintVisible: (state): boolean =>
      Boolean(state.status && !state.status.done && !state.status.hint_dismissed),
  },
  actions: {
    async load() {
      try {
        this.status = await api.getOnboardingStatus();
        if (!this.decided) {
          this.decided = true;
          this.opened = wantsWizard(this.status);
        }
        this.error = "";
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
      } finally {
        this.loaded = true;
      }
    },
    async markSeen() {
      try {
        const status = await api.markOnboardingSeen();
        this.status = status;
        // 标记「欢迎页见过」不应把「首次必需配置未完成」一并吞掉：
        // 这里仍按同一规则决定是否保持展开（已展开时不会因此关闭）。
        if (!this.decided) {
          this.decided = true;
          this.opened = wantsWizard(status);
        }
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
      }
    },
    async saveProfile(payload: OnboardingProfilePayload) {
      this.saving = true;
      try {
        await api.saveOnboardingProfile(payload);
        await this.load();
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
        throw error;
      } finally {
        this.saving = false;
      }
    },
    async complete() {
      this.status = await api.completeOnboarding();
      this.dismissed = true;
      this.opened = false;
    },
    /**
     * 核对清单确认后的一次性写入。
     *
     * 写之前不产生任何持久化内容；写完之后才把向导收起来。
     */
    async submit(payload: OnboardingSubmitPayload) {
      this.saving = true;
      try {
        const result = await api.submitOnboarding(payload);
        await this.complete();
        return result;
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
        throw error;
      } finally {
        this.saving = false;
      }
    },
    async setHintDismissed(dismissed: boolean) {
      this.status = await api.setOnboardingHint(dismissed);
    },
    /**
     * 重新展开向导（对话页「继续设置」与设置页「重新运行设置助手」共用）。
     *
     * 向导一打开就记过 seen，后端的 show_wizard 已经翻成 false；这里是**本机重新打开**，
     * 所以直接把本地状态抬起来，不动后端版本记录。
     */
    reopen() {
      this.opened = true;
      this.dismissed = false;
    },
    closeForSession() {
      this.dismissed = true;
      this.opened = false;
    },
  },
});
