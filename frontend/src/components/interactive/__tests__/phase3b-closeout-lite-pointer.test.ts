/**
 * R1 收尾定向：轻量卡片在低缩放（25% / 40% / <25% 查看全部）下由画布统一入口命中：
 * 单击选中、Ctrl/Shift 多选、单卡拖动、中键平移、空格框选、点击空白取消选择。
 * 真实 PointerEvent（clientX/clientY/button/pointerId/修饰键）直接派发到画布，不调用任何内部方法。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { nextTick } from 'vue';
import BoardCanvas from '../BoardCanvas.vue';
import { useInteractiveStore } from '../../../stores/interactive';
import { emptyState } from '../../../interactive/board';
import type { BoardCard, BoardState } from '../../../interactive/types';

const VIEW_LEFT = 0;
const VIEW_TOP = 0;
const VIEW_W = 900;
const VIEW_H = 700;
const STAMP = '2026-01-01T00:00:00.000Z';
const BOARD = 'board_t';
const VIEW = { x: 200, y: 110, scale: 0.25 };

function mkCard(id: string, x: number, y: number, extra: Partial<BoardCard> = {}): BoardCard {
  return { id, kind: 'text', content: '卡片 ' + id, meta: {}, x, y, w: 300, h: 200, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, ...extra };
}
function board(cards: BoardCard[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState(BOARD), boardId: BOARD, cards, ...patch };
}
function pointer(type: string, x: number, y: number, opts: Partial<MouseEventInit> = {}): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true, ...opts });
}
function screenOf(view: { x: number; y: number; scale: number }, boardX: number, boardY: number): { x: number; y: number } {
  return { x: VIEW_LEFT + view.x + boardX * view.scale, y: VIEW_TOP + view.y + boardY * view.scale };
}
function bodyPoint(card: BoardCard, view = VIEW): { x: number; y: number } {
  return screenOf(view, card.x + card.w * 0.5, card.y + card.h * 0.55);
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let labels: string[];

function mountCanvas(view = VIEW, rect = { left: VIEW_LEFT, top: VIEW_TOP, width: VIEW_W, height: VIEW_H }): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  const v = wrapper.get('.board-viewport').element as HTMLElement;
  const shell = wrapper.get('.board-shell').element as HTMLElement;
  const makeRect = () => ({ left: rect.left, top: rect.top, right: rect.left + rect.width, bottom: rect.top + rect.height, width: rect.width, height: rect.height, x: rect.left, y: rect.top, toJSON: () => ({}) }) as DOMRect;
  v.getBoundingClientRect = makeRect;
  shell.getBoundingClientRect = makeRect;
  Object.defineProperty(v, 'clientWidth', { value: rect.width, configurable: true });
  Object.defineProperty(v, 'clientHeight', { value: rect.height, configurable: true });
  return wrapper;
}

async function flush(times = 3): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => { if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => resolve()); else setTimeout(resolve, 0); });
    await nextTick();
  }
}

function viewport(): HTMLElement { return wrapper!.get('.board-viewport').element as HTMLElement; }
/** 真实浏览器里完整卡片的 DOM 在画布之上：指针落在它上面时事件目标是 article，不是 viewport。 */
function pointerTargetAt(x: number, y: number): HTMLElement {
  const hit = wrapper!.findAll('article[data-im="card"]').find((el) => {
    const html = el.element as HTMLElement;
    const left = Number.parseFloat(html.style.left || 'NaN'); const top = Number.parseFloat(html.style.top || 'NaN');
    const w = Number.parseFloat(html.style.width || 'NaN'); const h = Number.parseFloat(html.style.height || 'NaN');
    if (![left, top, w, h].every(Number.isFinite)) return false;
    const sx = VIEW.x + left * VIEW.scale; const sy = VIEW.y + top * VIEW.scale;
    return x >= sx && x <= sx + w * VIEW.scale && y >= sy && y <= sy + h * VIEW.scale;
  });
  return (hit?.element as HTMLElement | undefined) ?? viewport();
}
function domCardIds(): string[] { return wrapper!.findAll('[data-im="card"]').map((el) => String(el.attributes('data-card-id'))); }
function editableCount(): number { return wrapper!.findAll('[data-im="card-editor"], textarea').length; }
function surfaceTransform(): string { return (wrapper!.get('.board-surface').element as HTMLElement).style.transform; }

function setView(view: { x: number; y: number; scale: number }): void {
  localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(view));
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.boardId = BOARD;
  store.board = board([]);
  store.boardLoadedOnce = true;
  labels = [];
  vi.spyOn(store, 'commit').mockImplementation((next: BoardState, label: string) => {
    labels.push(label);
    store.board = { ...next, boardId: store.boardId };
  });
});
afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  document.body.innerHTML = '';
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('R1 轻量卡片：25% 真实指针入口', () => {
  it('25% 下单卡在轻量层：单击只选中，不位移、不进入编辑，真实工具栏卡升级为完整组件', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    expect(domCardIds(), '25% 初始应为轻量层，不挂完整 BoardCard').toEqual([]);
    const p = bodyPoint(c1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    // 首次按下立即生效（不等 nextTick 才丢）：选择在一次 pointerdown 内完成
    expect(store.board!.selection).toEqual(['c0001']);
    expect(labels).toEqual(['选择卡片']);
    await flush();
    // 当前工具栏所有者为完整交互组件；未进入编辑
    expect(domCardIds()).toEqual(['c0001']);
    expect(editableCount()).toBe(0);
    const article = wrapper!.get('article[data-im="card"]');
    expect(article.attributes('data-card-state')).toBe('normal');
    // 指针抬起：纯单击不产生任何板面改动、不移动卡片、不平移视图
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush();
    expect(labels).toEqual(['选择卡片']);
    expect(store.board!.cards.map((card) => [card.id, card.x, card.y])).toEqual([['c0001', 120, 130], ['c0002', 520, 130]]);
    expect(store.board!.selection).toEqual(['c0001']);
    expect(surfaceTransform()).toContain('translate(200px, 110px) scale(0.25)');
  });

  it('25% 拖动单卡：移动的是卡片，不是画布；一次提交、松手回到数据坐标', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    const p = bodyPoint(c1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    // 4px 阈值内不动；超过后按板面单位移动（屏幕 +16,+8 → 世界 +64,+32）
    window.dispatchEvent(pointer('pointermove', p.x + 2, p.y + 1));
    await nextTick();
    expect(surfaceTransform()).toContain('translate(200px, 110px) scale(0.25)');
    window.dispatchEvent(pointer('pointermove', p.x + 16, p.y + 8));
    await nextTick();
    window.dispatchEvent(pointer('pointermove', p.x + 16, p.y + 8));
    await nextTick();
    // 拖动中只预演：板面坐标不变，画布视图一个字段都不动
    expect(store.board!.cards[0]).toMatchObject({ x: 120, y: 130 });
    expect(surfaceTransform()).toContain('translate(200px, 110px) scale(0.25)');
    window.dispatchEvent(pointer('pointerup', p.x + 16, p.y + 8));
    await flush();
    expect(labels).toEqual(['选择卡片', '移动卡片']);
    expect(store.board!.cards.find((card) => card.id === 'c0001')).toMatchObject({ x: 184, y: 162 });
    expect(store.board!.cards.find((card) => card.id === 'c0002')).toMatchObject({ x: 520, y: 130 });
    expect(surfaceTransform()).toContain('translate(200px, 110px) scale(0.25)');
  });

  it('25% Ctrl 加选与取消：选择集合正确，非工具栏所有者回到轻量层', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    const p1 = bodyPoint(c1); const p2 = bodyPoint(c2);
    viewport().dispatchEvent(pointer('pointerdown', p1.x, p1.y));
    window.dispatchEvent(pointer('pointerup', p1.x, p1.y));
    await flush();
    expect(store.board!.selection).toEqual(['c0001']);
    viewport().dispatchEvent(pointer('pointerdown', p2.x, p2.y, { ctrlKey: true }));
    window.dispatchEvent(pointer('pointerup', p2.x, p2.y));
    await flush();
    expect(store.board!.selection).toEqual(['c0001', 'c0002']);
    expect(domCardIds(), '只有最后选中的工具栏所有者保持完整挂载').toEqual(['c0002']);
    // Ctrl 再点 c0002 取消选择：所有者回到 c0001，c0002 回落轻量（此时 c0002 是完整卡，事件目标是 article）
    pointerTargetAt(p2.x, p2.y).dispatchEvent(pointer('pointerdown', p2.x, p2.y, { ctrlKey: true }));
    window.dispatchEvent(pointer('pointerup', p2.x, p2.y));
    await flush();
    expect(store.board!.selection).toEqual(['c0001']);
    expect(domCardIds()).toEqual(['c0001']);
    expect(labels.filter((label) => label === '加选 / 减选卡片').length).toBe(2);
  });

  it('25% Shift 多选：在轻量卡片上生效', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    const p1 = bodyPoint(c1); const p2 = bodyPoint(c2);
    viewport().dispatchEvent(pointer('pointerdown', p1.x, p1.y));
    window.dispatchEvent(pointer('pointerup', p1.x, p1.y));
    await flush();
    viewport().dispatchEvent(pointer('pointerdown', p2.x, p2.y, { shiftKey: true }));
    window.dispatchEvent(pointer('pointerup', p2.x, p2.y));
    await flush();
    expect(store.board!.selection).toEqual(['c0001', 'c0002']);
    expect(domCardIds()).toEqual(['c0002']);
  });

  it('25% 中键在卡片上仍是平移画布：不选中、不拖动、不改板面', async () => {
    const c1 = mkCard('c0001', 120, 130);
    setView(VIEW);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = bodyPoint(c1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y, { button: 1 }));
    await nextTick();
    window.dispatchEvent(pointer('pointermove', p.x + 12, p.y + 6, { button: 1 }));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p.x + 12, p.y + 6, { button: 1 }));
    await flush();
    expect(store.board!.selection).toEqual([]);
    expect(labels).toEqual([]);
    expect(surfaceTransform()).toContain('translate(212px, 116px) scale(0.25)');
    expect(store.board!.cards[0]).toMatchObject({ x: 120, y: 130 });
  });

  it('25% 空格 + 拖动仍是框选：轻量卡不被拖动，画布不平移', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    const p1 = bodyPoint(c1);
    window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
    await nextTick();
    viewport().dispatchEvent(pointer('pointerdown', p1.x, p1.y));
    await nextTick();
    // 屏幕 +40,+10 → 世界 +160,+40：只覆盖 c0001，不扫到右侧 c0002
    window.dispatchEvent(pointer('pointermove', p1.x + 40, p1.y + 10));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p1.x + 40, p1.y + 10));
    await flush();
    window.dispatchEvent(new KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true }));
    expect(store.board!.selection).toEqual(['c0001']);
    expect(store.board!.cards[0]).toMatchObject({ x: 120, y: 130 });
    expect(surfaceTransform()).toContain('translate(200px, 110px) scale(0.25)');
    expect(labels).toEqual(['框选卡片']);
  });

  it('25% 点击空白取消选择：当前卡回落轻量层，视图不动', async () => {
    const c1 = mkCard('c0001', 120, 130);
    setView(VIEW);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = bodyPoint(c1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush();
    expect(domCardIds()).toEqual(['c0001']);
    viewport().dispatchEvent(pointer('pointerdown', VIEW_W - 30, VIEW_H - 30));
    window.dispatchEvent(pointer('pointerup', VIEW_W - 30, VIEW_H - 30));
    await flush();
    expect(store.board!.selection).toEqual([]);
    expect(domCardIds()).toEqual([]);
    expect(labels).toEqual(['选择卡片', '清空选择']);
    expect(surfaceTransform()).toContain('translate(200px, 110px) scale(0.25)');
  });

  it('25% 点击文件卡 / 折叠卡：选中并显示真实工具栏，不进入编辑', async () => {
    for (const card of [
      mkCard('f0001', 120, 130, { kind: 'file', content: '', meta: { file: { name: '报告.pdf', attachmentId: 'att-pdf', size: 100 } } }),
      mkCard('t0001', 120, 130, { folded: true, content: '折叠标题' }),
    ]) {
      wrapper?.unmount(); wrapper = null; document.body.innerHTML = ''; localStorage.clear();
      setView(VIEW);
      store.board = board([card]);
      mountCanvas();
      await flush();
      // 折叠卡只显示 60px 高的标题行：点击真实可见的折叠区域，而不是折叠前的整卡中心。
      const p = card.folded ? screenOf(VIEW, card.x + card.w * 0.5, card.y + 30) : bodyPoint(card);
      viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
      window.dispatchEvent(pointer('pointerup', p.x, p.y));
      await flush();
      expect(store.board!.selection).toEqual([card.id]);
      expect(domCardIds()).toEqual([card.id]);
      expect(wrapper!.find('[data-im="card-toolbar"]').exists()).toBe(true);
      expect(wrapper!.find('[data-im="card-editor"]').exists()).toBe(false);
      expect(wrapper!.get('article[data-im="card"]').attributes('data-card-state')).not.toBe('editing');
    }
  });

  it('25% 选中轻量卡后：真实工具栏 / 尺寸把手 / 连接点可用；拖 SE 把手提交一次尺寸', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    const p = bodyPoint(c1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush();
    expect(wrapper!.find('[data-im="card-toolbar"]').exists()).toBe(true);
    expect(wrapper!.findAll('[data-im="connect-point"]').length).toBe(4);
    const handle = wrapper!.get('[data-resize-card-id="c0001"] [data-resize-handle="se"]');
    const corner = screenOf(VIEW, 120 + 300, 130 + 200);
    handle.element.dispatchEvent(pointer('pointerdown', corner.x, corner.y));
    await nextTick();
    document.dispatchEvent(pointer('pointermove', corner.x + 20, corner.y + 10));
    await nextTick();
    document.dispatchEvent(pointer('pointerup', corner.x + 20, corner.y + 10));
    await flush();
    const resized = store.board!.cards.find((card) => card.id === 'c0001')!;
    expect(resized.w).toBeGreaterThan(300);
    expect(resized.h).toBeGreaterThan(200);
    expect(labels).toContain('调整卡片尺寸');
    expect(store.board!.cards.find((card) => card.id === 'c0002')).toMatchObject({ x: 520, y: 130 });
  });

  it('25% 从选中轻量卡的连接点拖到另一张轻量卡：建立 1 条关系并打开关系编辑', async () => {
    const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
    setView(VIEW);
    store.board = board([c1, c2]);
    mountCanvas();
    await flush();
    const p = bodyPoint(c1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush();
    const top = wrapper!.findAll('[data-im="connect-point"]').find((el) => el.attributes('data-side') === 'top')!;
    const start = screenOf(VIEW, 120 + 150, 130);
    const target = screenOf(VIEW, 520 + 150, 130 + 100);
    top.element.dispatchEvent(pointer('pointerdown', start.x, start.y));
    await nextTick();
    window.dispatchEvent(pointer('pointermove', target.x, target.y));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', target.x, target.y));
    await flush();
    expect(store.board!.links).toHaveLength(1);
    expect(labels.some((label) => label.includes('新建关系'))).toBe(true);
    expect(wrapper!.find('[data-im="link-meaning"]').exists()).toBe(true);
    expect(store.board!.cards.map((card) => [card.id, card.x, card.y])).toEqual([['c0001', 120, 130], ['c0002', 520, 130]]);
  });

  it('40% 与查看全部(<25%) 同样由轻量层命中：单击选中、拖动改卡不改画布', async () => {
    for (const view of [{ x: 200, y: 110, scale: 0.4 }, { x: 60, y: 90, scale: 0.16 }]) {
      wrapper?.unmount(); wrapper = null; document.body.innerHTML = ''; localStorage.clear();
      const c1 = mkCard('c0001', 120, 130); const c2 = mkCard('c0002', 520, 130);
      setView(view);
      store.board = board([c1, c2]);
      mountCanvas(view);
      await flush();
      expect(domCardIds(), 'scale=' + view.scale).toEqual([]);
      const p = bodyPoint(c1, view);
      viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
      window.dispatchEvent(pointer('pointerup', p.x, p.y));
      await flush();
      expect(store.board!.selection, 'scale=' + view.scale).toEqual(['c0001']);
      expect(domCardIds()).toEqual(['c0001']);
      // 工具栏所有者已升级：拖动由完整 BoardCard 继续处理（同一套 onDragStart / dropCard）
      const article = wrapper!.get('article[data-im="card"]').element as HTMLElement;
      const q = screenOf(view, 120 + 300 * 0.5, 130 + 200 * 0.55);
      article.dispatchEvent(pointer('pointerdown', q.x, q.y));
      await nextTick();
      window.dispatchEvent(pointer('pointermove', q.x + 8, q.y + 4));
      await nextTick();
      window.dispatchEvent(pointer('pointerup', q.x + 8, q.y + 4));
      await flush();
      const moved = store.board!.cards.find((card) => card.id === 'c0001')!;
      expect(moved.x, 'scale=' + view.scale).toBeCloseTo(120 + 8 / view.scale, 3);
      expect(surfaceTransform()).toContain('translate(' + view.x + 'px, ' + view.y + 'px) scale(' + view.scale + ')');
      expect(store.board!.selection).toContain('c0001');
    }
  });
});