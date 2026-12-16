import { describe, it, expect } from 'vitest';
import { createBoardViewStateStore } from '../boardViewState';
describe('lead board view state store', () => {
it('keeps entries across remounts but isolates board switching and drops entries on clear', () => {
const s=createBoardViewStateStore('b1'); s.ensure('c1').detailDismissed=true; s.ensure('c1').autoDetail=true; s.ensure('c1').readingScrollTop=128;
expect(s.get('c1')?.detailDismissed).toBe(true); s.setBoard('b2'); expect(s.get('c1')).toBeUndefined(); expect(s.size()).toBe(0);
s.ensure('c1').imageDetailOpen=true; s.setBoard('b1'); expect(s.get('c1')).toBeUndefined(); s.ensure('c2'); s.forgetCard('c2'); expect(s.size()).toBe(0);
});
it('does not share maps between stores/boards',()=>{const a=createBoardViewStateStore('b1'); const b=createBoardViewStateStore('b1'); a.ensure('x').readingScrollTop=8; expect(b.get('x')).toBeUndefined(); expect(a.get('x')?.readingScrollTop).toBe(8);});
});