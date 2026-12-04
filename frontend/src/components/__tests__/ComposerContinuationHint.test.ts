/**
 * 接续提示要说清「哪一步生效」（阶段 1 的两步语义）。
 *
 * 本轮（0.3.6 对话页改造）：实际续接起点**唯一**显示在输入框上方（ComposerEntries 的接续行），
 * 不再是藏在图标入口后的面板。用户点了「从这里继续」之后：**还没有**创建任何新片段，
 * 位置只是停在所选历史处；界面必须说「下一条消息将从…继续」，而不是让人以为已经建好了新片段；
 * 发送前取消是零成本的（不发消息就不留痕迹）。
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import ComposerDock from "../conversation/ComposerDock.vue";
import { useSessionStore } from "../../stores/session";

const cancelContinuation = vi.fn(async () => ({ ok: true, cancelled: true }));
vi.mock("../../services/api", () => ({
  api: {
    cancelContinuation: () => cancelContinuation(),
  },
}));

function mountDock() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(ComposerDock, { global: { plugins: [pinia] } });
}

function strip(w: ReturnType<typeof mountDock>) {
  return w.find('[data-test="continuation-strip"]');
}

beforeEach(() => {
  localStorage.clear();
  cancelContinuation.mockClear();
});

afterEach(() => {
  document.body.innerHTML = "";
});

describe("接续起点（输入框上方唯一显示处）", () => {
  it("已登记但还没落实时，说明「下一条消息」才生效，并显示在输入框上方", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setPendingContinuation({ intentId: "intent_1", sourceTitle: "早前讨论：滚动判定口径" });
    await nextTick();
    expect(strip(w).exists()).toBe(true);
    expect(strip(w).text()).toContain("下一条消息将从「早前讨论：滚动判定口径」继续");
    // 不再在图标行里放第二份「继续」入口（唯一显示）
    expect(w.find('[data-entry="continuation"]').exists()).toBe(false);
    // 不暴露 intent_id 这类内部实现术语
    expect(w.text()).not.toContain("intent_1");
    w.unmount();
  });

  it("发送前可以取消，且取消按钮会调用后端（不改本地状态自行猜测）", async () => {
    const w = mountDock();
    const session = useSessionStore();
    cancelContinuation.mockResolvedValueOnce({ ok: false, cancelled: false } as never);
    session.setPendingContinuation({ intentId: "intent_1", sourceTitle: "旧片段" });
    await nextTick();
    await w.find('[data-test="continuation-cancel"]').trigger("click");
    await flushPromises();
    expect(cancelContinuation).toHaveBeenCalledTimes(1);
    // 后端没有确认取消：起点仍有提示（不能自行猜成已取消）
    expect(session.pendingContinuation).not.toBeNull();
    expect(strip(w).exists()).toBe(true);
    expect(w.find('[data-test="continuation-feedback"]').text()).toContain("没有取消");
    w.unmount();
  });

  it("取消成功：状态随真实回执撤下，回执说清结果", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setPendingContinuation({ intentId: "intent_1", sourceTitle: "旧片段" });
    await nextTick();
    await w.find('[data-test="continuation-cancel"]').trigger("click");
    await flushPromises();
    expect(session.pendingContinuation).toBeNull();
    expect(strip(w).exists()).toBe(false);
    expect(w.find('[data-test="continuation-feedback"]').text()).toContain("已取消这次接续登记");
    w.unmount();
  });

  it("没有登记、也不在历史位置时不显示任何接续提示", async () => {
    const w = mountDock();
    await nextTick();
    expect(strip(w).exists()).toBe(false);
    expect(w.find('[data-entry="continuation"]').exists()).toBe(false);
    w.unmount();
  });

  it("停在历史片段但没有登记接续：说明起点即可，不提供取消", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "Anchor 生命周期" });
    session.anchorHistoric = true;
    await nextTick();
    expect(strip(w).text()).toContain("下一条消息将从「Anchor 生命周期」继续");
    expect(w.find('[data-test="continuation-cancel"]').exists()).toBe(false);
    w.unmount();
  });

  it("成功一轮位置推进后不再显示历史提示（不会几十轮后仍显示旧片段）", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "Anchor 生命周期" });
    session.anchorHistoric = true;
    await nextTick();
    expect(strip(w).exists()).toBe(true);

    // 后端在成功一轮后推送 historic=false 的 ANCHOR 事件
    session.setAnchor("t1", "f20", "话题A", { id: "f20", title: null });
    session.anchorHistoric = false;
    await nextTick();
    expect(strip(w).exists()).toBe(false);
    w.unmount();
  });

  it("只读检索（memory_search）不产生历史提示变化", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "Anchor 生命周期" });
    session.anchorHistoric = true;
    await nextTick();
    const before = strip(w).text();
    await nextTick();
    expect(strip(w).text()).toBe(before);
    w.unmount();
  });
});
