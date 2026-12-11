/**
 * 【审计 8fa8452 · F07 界面】本地删除与服务器修改相撞时的明确解决入口。
 *
 * 要求「保留依据并给出明确解决方式」：两个选择都必须在界面上可达，
 * 且各自只改本页候选（保持删除 / 恢复服务器版），不调用 QIO、不自动重复提交。
 *
 * 2026-12-09 界面改版：提交区说明区整块移除，冲突处理改为居中大弹窗（QModal）；
 * 两个明确选择仍在（data-im 不变），这里改成挂载后从弹窗里找，行为断言保持原样。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import SubmitCluster from "../SubmitCluster.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import * as board from "../../../interactive/board";

vi.mock("../../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({ pending: { expressions: [] } })),
  fetchVisibleRange: vi.fn(async () => ({ visibleRange: null })),
  fetchIntents: vi.fn(),
  saveDrafts: vi.fn(),
  saveBoardState: vi.fn(async (_id: string, state: unknown) => ({ ok: true, seq: 1, savedAt: "t", state })),
  submitBoard: vi.fn(),
  checkMaterialImpact: vi.fn(),
}));

const mounted: VueWrapper[] = [];

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
  vi.clearAllMocks();
});

function seedConflict(store: ReturnType<typeof useInteractiveStore>): void {
  store.boardRemovalConflicts = {
    l1: {
      kind: "link",
      id: "l1",
      server: { id: "l1", src: "c1", dst: "c2", direction: false, meaning: "对方改过的含义", deleted: false },
    },
  };
}

/**
 * 挂提交区并把 QModal 的 Teleport 就地展开（否则内容在 body 上，wrapper 找不到）。
 * 冲突在挂载前就种下，弹窗一挂载即为打开态。
 */
function mountCluster(): { wrapper: VueWrapper; store: ReturnType<typeof useInteractiveStore> } {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useInteractiveStore();
  store.board = board.emptyState("board_t");
  seedConflict(store);
  const wrapper = mount(SubmitCluster, {
    global: { plugins: [pinia], stubs: { teleport: true } },
  });
  mounted.push(wrapper);
  return { wrapper, store };
}

describe("F07 删除冲突的界面入口", () => {
  it("居中弹窗显示对象与两种明确选择；「保持删除」清掉冲突并排一次保存", async () => {
    const { wrapper, store } = mountCluster();
    const spy = vi.spyOn(store, "resolveBoardRemovalConflict");

    // 2026-12-09：冲突从说明区挪进居中大弹窗，仍然必须给明确解决入口（F07）
    const dialog = wrapper.get('[data-modal-id="interactive-submit-conflict"]');
    expect(dialog.text()).toContain("有对象在服务器上被改过");
    expect(dialog.text()).toContain("l1");
    const rows = dialog.findAll('[data-im="board-removal-conflict-row"]');
    expect(rows, "相撞时每条对象都要有一行明确选择").toHaveLength(1);
    expect(dialog.find('[data-im="board-removal-keep-deleted"]').exists()).toBe(true);
    expect(dialog.find('[data-im="board-removal-restore-server"]').exists()).toBe(true);

    await dialog.get('[data-im="board-removal-keep-deleted"]').trigger("click");
    expect(spy, "保持删除必须走 store.resolveBoardRemovalConflict").toHaveBeenCalledWith("l1", "keep-deleted");
    spy.mockRestore();
  });

  it("「恢复服务器版」也走同一个 store 入口（保留依据 → 用户明确选择）", async () => {
    const { wrapper, store } = mountCluster();
    const spy = vi.spyOn(store, "resolveBoardRemovalConflict");

    await wrapper.get('[data-im="board-removal-restore-server"]').trigger("click");
    expect(spy).toHaveBeenCalledWith("l1", "restore-server");
    spy.mockRestore();
  });
});