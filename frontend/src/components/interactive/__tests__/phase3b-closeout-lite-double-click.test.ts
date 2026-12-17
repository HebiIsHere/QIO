/**
 * R1 收尾定向：轻量卡片双击语义（文字 / 成果 → 受控编辑；文件 / 图片 / 折叠 / 遗留 → 不编辑、不新增；空白 → 新增）。
 * 全程派发真实 PointerEvent/MouseEvent 到画布，不调用内部方法。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { nextTick } from 'vue';
import BoardCanvas from '../BoardCanvas.vue';
import { useInteractiveStore } from '../../../stores/interactive';
import { emptyState } from '../../../interactive/board';
import type { BoardCard, BoardState } from '../../../interactive/types';

const VIEW_W = 1100; const VIEW_H = 760;
const STAMP = '2026-01-01T00:00:00.000Z';
const BOARD = 'board_t';
const VIEW = { x: 200, y: 110, scale: 0.25 };

function mkCard(id: string, kind: BoardCard['kind'], x: number, y: number, extra: Partial<BoardCard> = {}): BoardCard {
  return { id, kind, content: '正文 ' + id, meta: {}, x, y, w: 300, h: 200, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, ...extra };
}
function board(cards: BoardCard[], patch: Partial<BoardState> = {}): BoardState { return { ...emptyState(BOARD), boardId: BOARD, cards, ...patch }; }
function pointer(type: string, x: number, y: number, opts: Partial<MouseEventInit> = {}): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true, ...opts });
}
function screenOf(boardX: number, boardY: number, view = VIEW): { x: number; y: number } {
  return { x: view.x + boardX * view.scale, y: view.y + boardY * view.scale };
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let labels: string[];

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
async function flush(times = 4): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => { if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => resolve()); else setTimeout(resolve, 0); });
    await nextTick();
  }
}
function viewport(): HTMLElement { return wrapper!.get('.board-viewport').element as HTMLElement; }
function cards(): BoardCard[] { return [...store.board!.cards]; }
function editable(): HTMLElement | null { return wrapper!.find('[data-im="card-editor"], [data-im="card-body"] [contenteditable="true"], textarea').element as HTMLElement | null; }

/** 真实双击顺序：pointerdown/mousedown/pointerup/mouseup/click ×2，然后 dblclick。 */
async function realDoubleClick(x: number, y: number): Promise<void> {
  const targetOf = (): EventTarget => document.elementFromPoint?.(x, y) ?? viewport();
  for (let i = 0; i < 2; i += 1) {
    const downTarget = (i === 0 ? viewport() : (wrapper!.findAll('article[data-im="card"]').length > 0 && pointInCardElement(x, y) ? wrapper!.get('article[data-im="card"]').element : viewport()));
    downTarget.dispatchEvent(pointer('pointerdown', x, y));
    await nextTick();
    const upTarget = pointInCardElement(x, y) ? wrapper!.get('article[data-im="card"]').element : viewport();
    upTarget.dispatchEvent(pointer('pointerup', x, y));
    await flush(1);
    upTarget.dispatchEvent(pointer('click', x, y));
    await nextTick();
  }
  const dblTarget = pointInCardElement(x, y) ? wrapper!.get('article[data-im="card"]').element : viewport();
  dblTarget.dispatchEvent(new MouseEvent('dblclick', { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true }));
  await flush(3);
}
function pointInCardElement(x: number, y: number): boolean {
  const els = wrapper?.findAll('article[data-im="card"]') ?? [];
  return els.some((el) => {
    const html = el.element as HTMLElement;
    const left = Number.parseFloat(html.style.left || 'NaN'); const top = Number.parseFloat(html.style.top || 'NaN');
    const w = Number.parseFloat(html.style.width || 'NaN');
    // 折叠卡的真实高度由 CSS 折叠外观决定（style.height 为 auto，jsdom 无布局）；按 60px 标题行判断命中。
    const rawH = Number.parseFloat(html.style.height || 'NaN');
    const h = Number.isFinite(rawH) ? rawH : (html.getAttribute('data-card-state') === 'folded' ? 60 : Number.NaN);
    if (![left, top, w, h].every(Number.isFinite)) return false;
    const sx = VIEW.x + left * VIEW.scale; const sy = VIEW.y + top * VIEW.scale;
    return x >= sx && x <= sx + w * VIEW.scale && y >= sy && y <= sy + h * VIEW.scale;
  });
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.boardId = BOARD; store.board = board([]); store.boardLoadedOnce = true;
  labels = [];
  vi.spyOn(store, 'commit').mockImplementation((next: BoardState, label: string) => { labels.push(label); store.board = { ...next, boardId: store.boardId }; });
});
afterEach(() => { wrapper?.unmount(); wrapper = null; document.body.innerHTML = ''; localStorage.clear(); vi.restoreAllMocks(); });

describe('R1 轻量卡双击：文字/成果进入受控编辑，不新增', () => {
  it('25% 双击文字卡：选中原卡、进入编辑态且焦点在正文，不新增卡片、不产生额外 blank 保存', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard('c0001', 'text', 120, 130, { content: 'test the board' });
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = screenOf(120 + 150, 130 + 110);
    await realDoubleClick(p.x, p.y);
    expect(cards().map((card) => card.id), '不新增卡片').toEqual(['c0001']);
    expect(labels).not.toContain('双击空白处新建文字卡');
    expect(store.board!.selection).toEqual(['c0001']);
    const article = wrapper!.get('article[data-im="card"]');
    expect(article.attributes('data-card-state')).toBe('editing');
    const editor = wrapper!.get('[data-im="card-editor"]').element as HTMLElement;
    expect(document.activeElement, '焦点落在正文编辑区').toBe(editor);
    expect(editor.textContent).toContain('test the board');
    expect(labels.filter((label) => label !== '选择卡片')).toEqual([]);
  });

  it('25% 双击成果卡(reply)：进入编辑态，不新增', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const r1 = mkCard('r0001', 'reply', 140, 140, { content: '# 关键标题\n\n正文结果。' });
    store.board = board([r1]);
    mountCanvas();
    await flush();
    const p = screenOf(140 + 150, 140 + 110);
    await realDoubleClick(p.x, p.y);
    expect(cards().map((card) => card.id)).toEqual(['r0001']);
    expect(wrapper!.get('article[data-im="card"]').attributes('data-card-state')).toBe('editing');
    expect(wrapper!.find('[data-im="card-editor"], [contenteditable="true"]').exists()).toBe(true);
  });
});

describe('R1 轻量卡双击：文件/图片/折叠/遗留沿用原语义', () => {
  it.each([
    ['文件卡', mkCard('f1', 'file', 120, 130, { content: '', meta: { file: { name: '报告.pdf', attachmentId: 'att-pdf', size: 100 } } })],
    ['图片卡', mkCard('i1', 'file', 120, 130, { content: '', meta: { file: { name: '照片.png', attachmentId: 'att-img', size: 100 } } })],
    ['折叠文字卡', mkCard('t1', 'text', 120, 130, { folded: true, content: '折叠标题' })],
    ['遗留代码卡', mkCard('k1', 'code', 120, 130, { content: 'const x = 1;', meta: { language: 'ts' } })],
  ] as const)('25% 双击%s：不进入编辑、不新增卡片', async (_name, cardModel) => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    store.board = board([{ ...cardModel }]);
    mountCanvas();
    await flush();
    // 折叠卡只显示 60px 高的标题行；点击必须落在真实可见的折叠区域内（不是折叠前的整卡中心）。
    const p = screenOf(120 + 150, 130 + (cardModel.folded ? 30 : 110));
    await realDoubleClick(p.x, p.y);
    console.log('DBG', _name, 'sel', JSON.stringify(store.board?.selection), 'articles', wrapper!.findAll('article[data-im="card"]').length, 'toolbarOwner', wrapper!.find('[data-im="card-toolbar-host"]').attributes('data-owner-card-id'), 'liteCount', wrapper!.find('[data-im="board-lite-canvas"]').attributes('data-li-card-count'));
    expect(cards().map((card) => card.id)).toEqual([cardModel.id]);
    expect(labels).not.toContain('双击空白处新建文字卡');
    expect(wrapper!.find('[data-im="card-editor"]').exists()).toBe(false);
    expect(wrapper!.get('article[data-im="card"]').attributes('data-card-state')).not.toBe('editing');
  });
});

describe('R1 轻量卡双击：空白新增保持，连续激活目标变化只认同卡', () => {
  it('25% 空白双击仍然新增文字卡并进入编辑；原卡不动', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard('c0001', 'text', 120, 130);
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = { x: VIEW_W - 120, y: VIEW_H - 160 };
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush(1);
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush(1);
    viewport().dispatchEvent(new MouseEvent('dblclick', { clientX: p.x, clientY: p.y, button: 0, bubbles: true, cancelable: true }));
    await flush();
    expect(cards()).toHaveLength(2);
    expect(cards()[0].id).toBe('c0001');
    expect(cards()[1].kind).toBe('text');
    expect(store.board!.selection).toEqual([cards()[1].id]);
    expect(labels).toContain('双击空白处新建文字卡');
    expect(wrapper!.find('[data-im="card-editor"]').exists()).toBe(true);
  });

  it('第一次按下升级后浏览器 dblclick 目标变成画布：RecentCardActivation 仍把双击交给原卡编辑，不误新增', async () => {
    localStorage.setItem('qio-board-view:' + BOARD, JSON.stringify(VIEW));
    const c1 = mkCard('c0001', 'text', 120, 130, { content: 'test the board' });
    store.board = board([c1]);
    mountCanvas();
    await flush();
    const p = screenOf(120 + 150, 130 + 110);
    // 第一次真实按下（命中 Canvas 轻量卡）→ 选中并升级为 Vue 卡
    viewport().dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush(1);
    expect(wrapper!.find('article[data-im="card"]').exists()).toBe(true);
    // 第二次按下（完整卡自己的 pointerdown）→ 浏览器 dblclick 目标却落在画布：绝不能当空白新增
    wrapper!.get('article[data-im="card"]').element.dispatchEvent(pointer('pointerdown', p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer('pointerup', p.x, p.y));
    await flush(1);
    viewport().dispatchEvent(new MouseEvent('dblclick', { clientX: p.x, clientY: p.y, button: 0, bubbles: true, cancelable: true }));
    await flush();
    expect(cards().map((card) => card.id)).toEqual(['c0001']);
    expect(labels).not.toContain('双击空白处新建文字卡');
    expect(wrapper!.get('article[data-im="card"]').attributes('data-card-state')).toBe('editing');
  });
});
