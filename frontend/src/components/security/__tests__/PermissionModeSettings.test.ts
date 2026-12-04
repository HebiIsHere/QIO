/**
 * 权限模式设置段（R9 契约 §1 + PDF 13）—— 定向测试。
 *
 * PDF 13 的行为口径：
 * - 三档用一组共用的「读取 / 修改 / 审批」列对齐；窄窗按同一顺序堆叠；
 * - 当前模式只由 radio 选中态表达，不再常驻复述「当前模式：…」，也没有阅读方式导语；
 * - 切换必须经 QConfirm 列出「新增能力 + 审批变化」，用户确认后才 PUT（user_confirmed=true）；
 * - Esc / 取消 / 焦点移动不写入；只有服务端接受后才更新选中态；
 * - 载入失败、保存中、待确认期间基线改变：不写入、如实提示；
 * - 旧值映射、兼容旧接口与唯一一段系统边界说明保留。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";

const mocks = vi.hoisted(() => ({
  getSecurityMode: vi.fn(),
  setSecurityMode: vi.fn(),
}));

vi.mock("../../../services/security", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/security")>();
  return {
    ...actual,
    getSecurityMode: mocks.getSecurityMode,
    setSecurityMode: mocks.setSecurityMode,
  };
});

import PermissionModeSettings from "../PermissionModeSettings.vue";
import { useSecurityStore } from "../../../stores/security";
import {
  PERMISSION_MODE_FACTS,
  PERMISSION_MODE_LABELS,
  PERMISSION_MODES,
} from "../../../services/security";

function makePinia() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return pinia;
}

const mounted: VueWrapper[] = [];
function mountSettings(): VueWrapper {
  const wrapper = mount(PermissionModeSettings, { global: { plugins: [makePinia()] } });
  mounted.push(wrapper as VueWrapper);
  return wrapper as VueWrapper;
}

function dialog(): HTMLElement | null {
  return document.querySelector('[role="dialog"]');
}
function dialogConfirm(): HTMLElement {
  const el = document.querySelector('[data-qio-confirm-action="confirm"]');
  if (!el) throw new Error("确认框里没有确认按钮");
  return el as HTMLElement;
}
function dialogCancel(): HTMLElement {
  const el = document.querySelector('[data-qio-confirm-action="cancel"]');
  if (!el) throw new Error("确认框里没有取消按钮");
  return el as HTMLElement;
}

async function settled(): Promise<void> {
  await nextTick();
  await flushPromises();
  await nextTick();
}

async function openConfirm(wrapper: VueWrapper, mode: string): Promise<void> {
  await wrapper.get('[data-mode="' + mode + '"]').trigger("click");
  await settled();
  expect(dialog(), "点另一个模式应先弹确认，而不是直接写入").not.toBeNull();
}

afterEach(() => {
  for (const wrapper of mounted.splice(0)) wrapper.unmount();
  document.body.innerHTML = "";
});

beforeEach(() => {
  mocks.getSecurityMode.mockReset();
  mocks.setSecurityMode.mockReset();
});

describe("三档共用「读取 / 修改 / 审批」列", () => {
  it("按 PERMISSION_MODES 顺序列出三档；当前模式只由 radio 选中态表达", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式", legacyValue: "default" });
    await settled();

    const options = w.findAll('[data-im="permission-mode-options"] [role="radio"]');
    expect(options.map((o) => o.attributes("data-mode"))).toEqual([...PERMISSION_MODES]);
    for (const mode of PERMISSION_MODES) {
      expect(w.text()).toContain(PERMISSION_MODE_LABELS[mode]);
    }
    expect(options[1].attributes("aria-checked")).toBe("true");
    expect(options[0].attributes("aria-checked")).toBe("false");
    expect(options[2].attributes("aria-checked")).toBe("false");
    // 半开态只属于「服务端已接受的模式」
    expect(w.get('[data-mode="restricted"]').attributes("data-selected")).toBe("1");
    expect(w.get('[data-mode="read_only"]').attributes("data-selected")).toBe("0");
  });

  it("每一档都按同一结构给出读取 / 修改 / 审批事实，并用读屏描述关联到选项", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    for (const mode of PERMISSION_MODES) {
      const option = w.get('[data-mode="' + mode + '"]');
      const facts = option.get("[data-mode-facts]");
      const factsId = facts.attributes("id");
      expect(factsId, mode).toBeTruthy();
      expect(option.attributes("aria-describedby")).toBe(factsId);
      expect(facts.attributes("data-mode-facts")).toBe(mode);
      // 同一结构、同一顺序：读取 → 修改 → 审批
      const cells = facts.findAll("[data-fact]");
      expect(cells.map((cell) => cell.attributes("data-fact")), mode).toEqual([
        "read",
        "write",
        "approval",
      ]);
      expect(cells[0].text()).toContain("读取");
      expect(cells[0].text()).toContain(PERMISSION_MODE_FACTS[mode].read);
      expect(cells[1].text()).toContain("修改");
      expect(cells[1].text()).toContain(PERMISSION_MODE_FACTS[mode].write);
      expect(cells[2].text()).toContain("审批");
      expect(cells[2].text()).toContain(PERMISSION_MODE_FACTS[mode].approval);
    }
  });

  it("移除常驻「当前模式」复述与阅读方式导语；旧值与兼容提示收进按需诊断", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式", legacyValue: "default", compat: true });
    await settled();

    expect(w.find('[data-im="permission-mode-current"]').exists()).toBe(false);
    expect(w.text()).not.toContain("当前模式：");
    expect(w.text()).not.toContain("三档用同一结构说明");

    const diag = w.get('[data-im="permission-mode-diagnostics"]');
    expect(diag.element.tagName).toBe("DETAILS");
    expect((diag.element as HTMLDetailsElement).open).toBe(false);
    expect(diag.find('[data-im="permission-mode-legacy"]').text()).toContain("default");
    expect(w.text()).toContain("兼容旧接口");
  });
});

describe("只有确认后才写入", () => {
  it("组件挂载不自动读取；旧值映射与旧接口兼容仍如实展示", async () => {
    mountSettings();
    await settled();
    expect(mocks.getSecurityMode).not.toHaveBeenCalled();

    const w2 = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式", legacyValue: "accept-edits", compat: true });
    await settled();
    const legacy = w2.get('[data-im="permission-mode-legacy"]').text();
    expect(legacy).toContain("旧设置接口");
    expect(legacy).toContain("accept-edits");
  });

  it("点另一个模式只弹确认，不写；取消与 Esc 都不写入", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    await openConfirm(w, "read_only");
    expect(mocks.setSecurityMode).not.toHaveBeenCalled();
    expect(store.mode).toBe("restricted");

    dialogCancel().click();
    await settled();
    expect(dialog()).toBeNull();
    expect(store.mode).toBe("restricted");

    await openConfirm(w, "unrestricted");
    // 确认框把焦点先给「取消」：危险动作不该因为一次回车就执行
    expect(document.activeElement).toBe(dialogCancel());
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await settled();
    expect(dialog()).toBeNull();
    expect(mocks.setSecurityMode).not.toHaveBeenCalled();
    expect(store.mode).toBe("restricted");
  });

  it("取消确认后把焦点还给触发选项（键盘用户不掉到页面开头）", async () => {
    // 焦点只对真实挂到 document 里的节点有意义：这个用例必须 attachTo。
    const w = mount(PermissionModeSettings, {
      attachTo: document.body,
      global: { plugins: [makePinia()] },
    }) as VueWrapper;
    mounted.push(w);
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    const trigger = w.get('[data-mode="unrestricted"]');
    (trigger.element as HTMLElement).focus();
    await trigger.trigger("click");
    await settled();
    expect(dialog()).not.toBeNull();
    expect(document.activeElement).toBe(dialogCancel());

    dialogCancel().click();
    await settled();
    expect(document.activeElement).toBe(trigger.element);
  });

  it("点击当前模式不弹确认、不发请求；焦点移动也不写入", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    const current = w.get('[data-mode="restricted"]');
    (current.element as HTMLElement).focus();
    await current.trigger("click");
    await settled();
    expect(dialog()).toBeNull();
    expect(mocks.setSecurityMode).not.toHaveBeenCalled();

    // 焦点在三个选项之间移动（不触发 click）
    const other = w.get('[data-mode="unrestricted"]');
    (other.element as HTMLElement).focus();
    (current.element as HTMLElement).focus();
    await settled();
    expect(dialog()).toBeNull();
    expect(mocks.setSecurityMode).not.toHaveBeenCalled();
  });

  it("确认后只写一次，且选中态只在服务端接受后才更新", async () => {
    let resolveWrite: (value: unknown) => void = () => {};
    mocks.setSecurityMode.mockImplementation(
      () => new Promise((resolve) => { resolveWrite = resolve as never; }),
    );
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    await openConfirm(w, "unrestricted");
    dialogConfirm().click();
    await settled();
    expect(mocks.setSecurityMode).toHaveBeenCalledTimes(1);
    expect(mocks.setSecurityMode).toHaveBeenCalledWith("unrestricted");
    // 服务端还没接受：不能提前把选中态改过去
    expect(store.mode).toBe("restricted");
    expect(w.get('[data-mode="restricted"]').attributes("aria-checked")).toBe("true");
    expect(w.get('[data-mode="unrestricted"]').attributes("aria-checked")).toBe("false");

    resolveWrite({ mode: "unrestricted", label: "完全无限制模式", legacyValue: "bypass", compat: false });
    await settled();
    expect(store.mode).toBe("unrestricted");
    expect(w.get('[data-mode="unrestricted"]').attributes("aria-checked")).toBe("true");
    const note = w.get('[data-im="permission-mode-switch-note"]').text();
    expect(note).toContain("新操作立即生效");
    expect(note).toContain("已经开始的执行沿用开始时的权限");
  });

  it("确认框列出新增能力与审批变化，方向按 PERMISSION_MODES 顺序判断", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    // 提高：受限 → 完全无限制
    await openConfirm(w, "unrestricted");
    const raise = dialog()!.textContent ?? "";
    expect(raise).toContain("提高权限");
    expect(raise).toContain("完全无限制模式");
    expect(raise).toContain(PERMISSION_MODE_FACTS.unrestricted.write);
    expect(raise).toContain(PERMISSION_MODE_FACTS.unrestricted.approval);
    expect(raise).toContain("新操作立即生效");
    dialogCancel().click();
    await settled();

    // 收紧：完全无限制 → 只读
    store.applyMode({ mode: "unrestricted", label: "完全无限制模式" });
    await settled();
    await openConfirm(w, "read_only");
    const tighten = dialog()!.textContent ?? "";
    expect(tighten).toContain("收紧权限");
    expect(tighten).toContain("只读模式");
    expect(tighten).toContain(PERMISSION_MODE_FACTS.read_only.write);
    expect(tighten).toContain(PERMISSION_MODE_FACTS.read_only.approval);
    dialogCancel().click();
    await settled();
  });

  it("待确认期间基线改变（重新读取到别的模式）：取消这次确认，0 次写入并提示重新核对", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    await openConfirm(w, "unrestricted");
    // 确认期间基线被服务端事实改写（例如另一次重新读取）
    store.applyMode({ mode: "read_only", label: "只读模式" });
    await settled();

    expect(dialog()).toBeNull();
    expect(mocks.setSecurityMode).not.toHaveBeenCalled();
    expect(w.get('[data-im="permission-mode-stale"]').text()).toContain("重新核对");
    // 选中态跟着基线走
    expect(w.get('[data-mode="read_only"]').attributes("aria-checked")).toBe("true");
  });

  it("正在保存时控件锁定，再点不会产生第二次写入", async () => {
    mocks.setSecurityMode.mockImplementation(() => new Promise(() => {}));
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    await openConfirm(w, "unrestricted");
    dialogConfirm().click();
    await settled();
    expect(store.saving).toBe(true);
    expect(w.get('[data-mode="read_only"]').attributes("disabled")).toBeDefined();
    await w.get('[data-mode="read_only"]').trigger("click");
    await settled();
    expect(dialog()).toBeNull();
    expect(mocks.setSecurityMode).toHaveBeenCalledTimes(1);
  });

  it("切换失败：保留原模式并显示原因（不假装已切换）", async () => {
    mocks.setSecurityMode.mockRejectedValue(new Error("PUT /api/security/mode -> 400：缺少用户确认"));
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "restricted", label: "受限模式" });
    await settled();

    await openConfirm(w, "unrestricted");
    dialogConfirm().click();
    await settled();

    expect(store.mode).toBe("restricted");
    expect(w.get('[data-mode="restricted"]').attributes("aria-checked")).toBe("true");
    expect(w.get('[data-im="permission-mode-error"]').text()).toContain("当前模式未改变");
  });
});

describe("载入失败与系统边界", () => {
  it("载入失败：选项不可切换、给出原因与重新读取；重新读取成功后可切换", async () => {
    mocks.getSecurityMode.mockRejectedValueOnce(new Error("HTTP 500"));
    const w = mountSettings();
    const store = useSecurityStore();
    await store.load();
    await settled();

    expect(store.loaded).toBe(false);
    expect(w.get('[data-im="permission-mode-status"]').text()).toContain("尚未读取");
    expect(w.get('[data-mode="unrestricted"]').attributes("disabled")).toBeDefined();
    await w.get('[data-mode="unrestricted"]').trigger("click");
    await settled();
    expect(dialog()).toBeNull();

    mocks.getSecurityMode.mockResolvedValueOnce({
      mode: "restricted",
      label: "受限模式",
      legacyValue: "default",
      compat: false,
    });
    await w.get('[data-im="permission-mode-reload"]').trigger("click");
    await settled();
    expect(store.loaded).toBe(true);
    expect(w.get('[data-mode="restricted"]').attributes("aria-checked")).toBe("true");
    expect(w.get('[data-mode="unrestricted"]').attributes("disabled")).toBeUndefined();
  });

  it("系统权限边界只写一次，且明确「受限子进程不是安全沙箱」", async () => {
    const w = mountSettings();
    const store = useSecurityStore();
    store.applyMode({ mode: "unrestricted", label: "完全无限制模式", legacyValue: "bypass" });
    await settled();

    const notes = w.findAll('[data-im="permission-mode-safety-note"]');
    expect(notes).toHaveLength(1);
    expect(notes[0].text()).toContain("受限子进程不是安全沙箱");
    expect(notes[0].text()).toContain("放宽不会自动批准等待中的审批");
  });
});
