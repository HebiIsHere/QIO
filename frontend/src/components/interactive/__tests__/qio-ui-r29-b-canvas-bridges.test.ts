/**
 * UI × R29 合并定向测试：BoardCanvas 同时接好两条显示态桥。
 *
 * 1) UI 材料预览：卡片 → 画布 → 页面（带真实 boardId + cardId + attachmentId）；
 * 2) R29 相关对话：卡片 → 画布 → 页面壳的 window 事件（按 messageId 定位历史消息）；
 * 并且画布仍 expose focusCard（独立材料预览关闭后把焦点还给原卡）。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import * as board from "../../../interactive/board";

function mountCanvas(): VueWrapper {
  const wrapper = mount(BoardCanvas, { attachTo: document.body });
  return wrapper;
}

describe("BoardCanvas × 卡片事件桥", () => {
  let wrapper: VueWrapper | null = null;

  beforeEach(() => {
    setActivePinia(createPinia());
    const store = useInteractiveStore();
    store.boardId = "bridge-board";
    store.board = board.addCard(board.emptyState("bridge-board"), {
      kind: "text",
      content: "被引用的材料",
    });
  });

  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    document.body.innerHTML = "";
  });

  it("材料预览：沿用 UI 的 material-preview，并补上画布才知道的 boardId", () => {
    wrapper = mountCanvas();
    const cardId = useInteractiveStore().board!.cards[0].id;
    const card = wrapper.findComponent({ name: "BoardCard" });
    expect(card.exists()).toBe(true);

    card.vm.$emit("material-preview", { cardId, attachmentId: "att-1" });

    const emitted = wrapper.emitted("material-preview") ?? [];
    expect(emitted).toHaveLength(1);
    expect(emitted[0][0]).toEqual({
      boardId: "bridge-board",
      cardId,
      attachmentId: "att-1",
    });
  });

  it("相关对话：沿用 R29 的 open-reference-message，转成页面壳监听的消息定位事件", () => {
    wrapper = mountCanvas();
    const cardId = useInteractiveStore().board!.cards[0].id;
    const card = wrapper.findComponent({ name: "BoardCard" });
    const received: unknown[] = [];
    const listener = (event: Event) => received.push((event as CustomEvent).detail);
    window.addEventListener("qio:interactive:reveal-message", listener);
    try {
      card.vm.$emit("open-reference-message", {
        messageId: "msg-1",
        refId: "ref-1",
        boardId: "bridge-board",
        topicId: "t1",
      });
    } finally {
      window.removeEventListener("qio:interactive:reveal-message", listener);
    }

    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({
      messageId: "msg-1",
      refId: "ref-1",
      boardId: "bridge-board",
      topicId: "t1",
    });
  });

  it("focusCard 仍暴露：把焦点还给当前板上的原卡；卡不存在时不伪造成功", async () => {
    wrapper = mountCanvas();
    await wrapper.vm.$nextTick();
    const cardId = useInteractiveStore().board!.cards[0].id;
    const exposed = wrapper.vm as unknown as { focusCard?: (cardId: string) => boolean };
    expect(typeof exposed.focusCard).toBe("function");
    expect(exposed.focusCard!(cardId)).toBe(true);
    expect(document.activeElement?.getAttribute("data-card-id")).toBe(cardId);
    expect(exposed.focusCard!("missing-card")).toBe(false);
  });
});
