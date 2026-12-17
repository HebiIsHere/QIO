/**
 * R1 收尾定向：错误的交互保护状态（点击 → 永久 editing / pendingFocus）与 500 卡遍历。
 * 只验证可观测行为（完整 BoardCard 挂载数与真实编辑态 / 提交标签），不调用内部 pin 方法。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { nextTick } from 'vue';
import BoardCanvas from '../BoardCanvas.vue';
import { useInteractiveStore } from '../../../stores/interactive';
import { emptyState } from '../../../interactive/board';
import type { BoardCard, BoardState } from '../../../interactive/types';

const VIEW_W = 1000; const VIEW_H = 720;
const STAMP = '2026-01-01T00:00:00.000Z';
const BOARD = 'board_t';
const VIEW = { x: 200, y: 110, scale: 0.25 };

function mkCard(i: number, x: number, y: number, extra: Partial<BoardCard> = {}): BoardCard {
  const id = 'c' + String(i).padStart(4, '0');
  return { id, kind: 'text', content: '卡片 ' + id, meta: {}, x, y, w: 100, h: 70, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, ...extra };
}
function board(cards: BoardCard[]): BoardState { return { ...emptyState(BOARD), boardId: BOARD, cards }; }
function pointer(type: string, x: number, y: number, opts: Partial<MouseEventInit> = {}): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true, ...opts });
}
function screenOf(boardX: number, boardY: number): { x: number; y: number } { return { x: VIEW.x + boardX * VIEW.scale, y: VIEW.y + boardY * VIEW.scale }; }

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let labels: string[];
let raf: Array<FrameRequestCallback> = [];
const origRaf = globalThis.requestAnimationFrame;
const origCaf = globalThis.cancelAnimationFrame;

function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  const v = wrapper.get('.board-viewport').element as HTMLElement;
  const shell = wrapper.get('.board-shell').element as HTMLElement;
  const rect = () => ({ left: 0, top: 0, right: VIEW_W, bottom: VIEW_H, width: VIEW_W, height: VIEW_H, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  v.getBoundingClientRect = rect; shell.getBoundingClientRect = rect;
  Object.defineProperty(v, 'clientWidth', { value: VIEW_W, configurable: true });
  Object.defineProperty(v, 'clientHeight', { value: VIEW_H, configurable: true });
  return wrapper;
}
async function flush(times = 3): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    const entries = raf; raf = [];
    for (const cb of entries) cb(performance.now());
    await nextTick();
  }
}
function viewport(): HTMLElement { return wrapper!.get('.board-viewport').element as HTMLElement; }
function mountedIds(): string[] { return wrapper!.findAll('[data-im="card"]').map((el) => String(el.attributes('data-card-id'))); }
function clickCard(card: BoardCard, modifiers: Partial<MouseEventInit> = {}): void {
  const p = screenOf(card.x + card.w * 0.5, card.y + card.h * 0.55);
  // 真实浏览器：完整卡 DOM 在画布之上，事件目标是 article；轻量卡才落到 viewport。
  const article = wrapper!.findAll('article[data-im="card"]').find((el) => el.attributes('data-card-id') === card.id);
  (article ? (article.element as HTMLElement) : viewport()).dispatchEvent(pointer('pointerdown', p.x, p.y, modifiers));
  window.dispatchEvent(pointer('pointerup', p.x, p.y, modifiers));
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.boardId = BOARD; store.board = board([]); store.boardLoadedOnce = true;
  labels = [];
  raf = [];
  globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { raf.push(cb); return raf.length; }) as typeof requestAnimationFrame;
  globalThis.cancelAnimationFrame = (() => {}) as typeof cancelAnimationFrame;
  vi.spyOn(store, 'commit').mockImplementation((next: BoardState, label: string) => { labels.push(label); store.board = { ...next, boardId: store.boardId }; });
});
afterEach(() => {
  wrapper?.unmount(); wrapper = null; document.body.innerHTML = ''; localStorage.clear();
  vi.useRealTimers();
  globalThis.requestAnimationFrame = origRaf; globalThis.cancelAnimationFrame = origCaf;
  vi.restoreAllMocks();
});

describe('R1 pin 释放：普通点击不是编辑，不永久占据完整挂载', () => {
  it('25% 依次点击 500 张轻量卡：每次选择生效，最多当前工具栏所有者 1 张完整挂载，其余回轻量层；没有任何编辑 / 新增', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    // 25 列 × 20 行 = 500 张卡，100×70 world，屏幕约 25×17.5px；相邻间隔 30 world(7.5px)，用中心点击不重叠
    const cards: BoardCard[] = [];
    for (let row = 0; row < 20; row += 1) for (let col = 0; col < 25; col += 1) cards.push(mkCard(row * 25 + col + 1, 20 + col * 130, 20 + row * 110));
    store.board = board(cards);
    mountCanvas();
    await flush();
    expect(mountedIds(), '初始 500 张都在轻量层').toEqual([]);
    const maxMounted: number[] = [];
    for (let i = 0; i < cards.length; i += 1) {
      const card = cards[i];
      clickCard(card);
      await nextTick();
      expect(store.board!.selection, '第 ' + (i + 1) + ' 次点击选中').toEqual([card.id]);
      expect(labels[labels.length - 1]).toBe('选择卡片');
      await flush(1);
      const ids = mountedIds();
      expect(ids, '仅当前卡完整挂载 @' + (i + 1)).toEqual([card.id]);
      maxMounted.push(ids.length);
    }
    expect(maxMounted.every((n) => n === 1)).toBe(true);
    expect(labels).toEqual(Array.from({ length: 500 }, () => '选择卡片'));
    expect(store.board!.cards).toHaveLength(500);
    expect(store.board!.cards.every((card) => card.kind === 'text' && !card.deleted && card.x === cards.find((c) => c.id === card.id)!.x)).toBe(true);
    // 没有任何一张处于编辑态
    expect(wrapper!.find('[data-im="card-editor"]').exists()).toBe(false);
    // 点空白：当前所有者释放，所有 500 张回到轻量层
    viewport().dispatchEvent(pointer('pointerdown', VIEW_W - 20, VIEW_H - 20));
    window.dispatchEvent(pointer('pointerup', VIEW_W - 20, VIEW_H - 20));
    await flush();
    expect(store.board!.selection).toEqual([]);
    expect(mountedIds()).toEqual([]);
    await wrapper!.unmount(); wrapper = null;
  }, 120000);

  it('单击结束（无编辑 / 无工具栏所有者，如 Ctrl 取消）后 activation 在安全时限内自动释放而不是永久', async () => {
    vi.useFakeTimers();
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard(1, 40, 40); const c2 = mkCard(2, 300, 40);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    // ctrl 点击 c1：选中后立即取消；已移除的卡不应留任何完整挂载
    const p1 = screenOf(c1.x + c1.w * 0.5, c1.y + c1.h * 0.55);
    // 先正常选中 c2 让工具栏所有者在 c2；再 Ctrl+点 c1：c1 只临时激活、取消选择，不当所有者
    clickCard(c2); await flush(2);
    expect(store.board!.selection).toEqual(['c0002']);
    expect(mountedIds()).toEqual(['c0002']);
    const before = labels.length;
    viewport().dispatchEvent(pointer('pointerdown', p1.x, p1.y, { ctrlKey: true }));
    window.dispatchEvent(pointer('pointerup', p1.x, p1.y, { ctrlKey: true }));
    await flush(1);
    expect(store.board!.selection).toEqual(['c0002', 'c0001']);
    expect(mountedIds()).toEqual(['c0001']);
    // 再次 Ctrl 点 c1 取消：c0001 不是工具栏所有者 → 立即释放其短期激活，回轻量层
    clickCard(c1, { ctrlKey: true });
    await flush(1);
    expect(store.board!.selection).toEqual(['c0002']);
    expect(mountedIds()).toEqual(['c0002']);
    expect(labels.slice(before)).toEqual(['加选 / 减选卡片', '加选 / 减选卡片']);
    // 即使不点空白、不 hover，activation 到点也会自行释放（不会永久保留）
    vi.advanceTimersByTime(3000);
    await flush(1);
    expect(mountedIds()).toEqual(['c0002']);
    vi.useRealTimers();
  });

  it('单击结束会释放临时激活：没有编辑时 activation 不会永久附着；仅工具栏当前卡保留完整组件', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard(1, 40, 40);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    clickCard(c1);
    await flush(2);
    expect(store.board!.selection).toEqual(['c0001']);
    // 当前卡是工具栏所有者，允许且仅允许这一张完整挂载（真实工具栏仍可见）
    expect(mountedIds()).toEqual(['c0001']);
    expect(wrapper!.find('[data-im="card-toolbar"]').exists()).toBe(true);
    expect(wrapper!.get('article[data-im="card"]').attributes('data-card-state')).toBe('normal');
    expect(wrapper!.find('[data-im="card-editor"]').exists()).toBe(false);
    // 新的一次按下在别处（空白）：上一张的所有权 / 激活随选择清空释放
    viewport().dispatchEvent(pointer('pointerdown', VIEW_W - 30, VIEW_H - 30));
    window.dispatchEvent(pointer('pointerup', VIEW_W - 30, VIEW_H - 30));
    await flush();
    expect(mountedIds()).toEqual([]);
  });
});

describe('R1 pin 释放：Escape / 失焦 / pointercancel / 删除 / 切板 / 卸载', () => {
  it('Escape 取消进行中的轻量卡拖动：不提交移动；松手后不残留拖动 / 激活挂载', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard(1, 40, 40);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = screenOf(c1.x + c1.w * 0.5, c1.y + c1.h * 0.55);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer('pointermove', p.x + 20, p.y + 10));
    await nextTick();
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p.x + 20, p.y + 10));
    await flush();
    expect(store.board!.cards[0]).toMatchObject({ x: 40, y: 40 });
    expect(labels).toEqual(['选择卡片']);
    // 选中仍在 → 工具栏所有者保持完整（允许）；再点空白则全部释放
    expect(mountedIds()).toEqual(['c0001']);
    viewport().dispatchEvent(pointer('pointerdown', VIEW_W - 30, VIEW_H - 30));
    window.dispatchEvent(pointer('pointerup', VIEW_W - 30, VIEW_H - 30));
    await flush();
    expect(mountedIds()).toEqual([]);
  });

  it('pointercancel 取消轻量卡拖动：不提交；窗口失焦同样释放手势与临时保护', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard(1, 40, 40);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = screenOf(c1.x + c1.w * 0.5, c1.y + c1.h * 0.55);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer('pointermove', p.x + 20, p.y + 10));
    await nextTick();
    window.dispatchEvent(pointer('pointercancel', p.x + 20, p.y + 10));
    await flush();
    expect(store.board!.cards[0]).toMatchObject({ x: 40, y: 40 });
    expect(labels).toEqual(['选择卡片']);
    // 选中仍在：工具栏所有者卡可完整挂载；清空选择后完全回轻量层
    expect(mountedIds()).toEqual(['c0001']);
    // 失焦 / 页面隐藏是统一取消出口：不应抛错，也不应残留进行中的手势。
    window.dispatchEvent(new Event('blur'));
    await flush();
    expect(store.board!.cards[0]).toMatchObject({ x: 40, y: 40 });
    expect(labels).toEqual(['选择卡片']);
    // 选中仍属当前工具栏所有者（允许完整挂载）；删除后所有保护释放。
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete', bubbles: true, cancelable: true }));
    await flush(2);
    expect(store.board!.selection).toEqual([]);
    expect(mountedIds()).toEqual([]);
  });

  it('删除当前选中卡：选择清空、完整挂载释放、卡片删除后不再保留任何保护', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard(1, 40, 40); const c2 = mkCard(2, 300, 40);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    clickCard(c1); await flush(2);
    expect(mountedIds()).toEqual(['c0001']);
    // 真实按钮入口不可见时的键盘删除：Delete 只在画布拥有焦点且对象可见生效；用组件菜单或直接派发 Delete
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete', bubbles: true, cancelable: true }));
    await flush(2);
    expect(store.board!.cards.map((card) => [card.id, card.deleted])).toEqual([['c0001', true], ['c0002', false]]);
    expect(store.board!.selection).toEqual([]);
    expect(mountedIds()).toEqual([]);
  });

  it('切换板面 / 卸载组件：激活计时器、连续双击记录与完整挂载全部清空，无迟到回调', async () => {
    vi.useFakeTimers();
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard(1, 40, 40);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    clickCard(c1);
    await flush(2);
    expect(mountedIds()).toEqual(['c0001']);
    // 切到 B 板：旧板卡片 / 选择 / 所有保护都不应残留
    // 与既有测试同一做法：先清空旧板选择 / 更新板面 id（store.board setter 是普通 ref，不自动改 boardId）。
    store.board = null;
    await flush(1);
    store.boardId = 'board_b';
    await flush(1);
    store.board = { ...emptyState('board_b'), boardId: 'board_b', cards: [mkCard(9, 40, 40)] };
    await flush(2);
    expect(mountedIds()).toEqual([]);
    // 卸载后推进定时器：不应抛错或复活任何状态
    await wrapper!.unmount(); wrapper = null;
    expect(() => vi.advanceTimersByTime(5000)).not.toThrow();
    vi.useRealTimers();
  });
});