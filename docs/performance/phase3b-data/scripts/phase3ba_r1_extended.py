"""Agent A R1 extended real-browser matrix on a production dist (real Edge headless + Playwright).
Isolated in-process HTTP fixture; no backend DB, no user data, no model calls. Real mouse/keyboard only;
no production internals are called or patched to simulate success.

Scenarios (driven via real pointer/keyboard):
  groups: two cards in group -> click lite member, toolbar visible; drag member within group -> position committed.
  resize: click lite card -> toolbar/resize handles visible -> drag SE resize handle -> w/h committed.
  link: click lite card A -> drag from connect-point to lite card B -> link editor / link created (or pickLinkCard unavailable).
  space: space+pointer drag on lite cards -> rect select selects both without moving cards or panning.
  middle: middle-button drag on lite card -> pans canvas, no selection/no card move.
  escape: drag lite card moved then Esc -> no commit, card back.
  scroll: wheel zoom from 40% to 25% and back to 40% -> lite/full handoff, selected toolbar keeps full card.
  cards500: 25x20 lite grid at 25% -> click each card sequentially via real mouse; only current toolbar owner full; then blank clears all.
"""
from __future__ import annotations
import argparse, asyncio, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase3b_e_visual import BOARD_ID, STAMP, State, serve, open_page, find_edge
from phase3ba_r1_pointer import READ_JS, wait_board_ready, parse_view

def base_card(id, kind, x, y, w, h, content='', **extra):
    c = {'id': id, 'kind': kind, 'x': x, 'y': y, 'w': w, 'h': h, 'content': content, 'meta': {}, 'checked': False, 'hidden': False, 'participation': 'included', 'version': 1, 'folded': False, 'bookmarked': False, 'deleted': False, 'createdAt': STAMP, 'updatedAt': STAMP}
    c.update(extra); return c

def fixture(kind):
    cards = [base_card('c0001', 'text', 120, 130, 300, 200, 'test the board'), base_card('c0002', 'text', 520, 130, 300, 200, 'second card for multi-select')]
    groups = []; links = []
    if kind == 'groups':
        cards[0]['x'] = 90; cards[0]['y'] = 120; cards[1]['x'] = 130; cards[1]['y'] = 360
        groups = [{'id': 'g1', 'name': '验收组', 'defaultName': False, 'ordered': False, 'x': 60, 'y': 70, 'w': 420, 'h': 530, 'members': ['c0001', 'c0002'], 'collapsed': False, 'deleted': False, 'createdAt': STAMP, 'updatedAt': STAMP, 'version': 1}]
    if kind == 'link':
        cards = [base_card('c0001', 'text', 250, 350, 300, 180, 'link source'), base_card('c0002', 'text', 250, 50, 300, 180, 'link target')]
    if kind == 'cards500':
        cards = [base_card('c%04d' % (i + 1), 'text', 20 + (i % 25) * 120, 20 + (i // 25) * 80, 80, 50, 'card %d' % (i + 1)) for i in range(500)]
    return {'boardId': BOARD_ID, 'seq': 3, 'updatedAt': STAMP, 'cards': cards, 'groups': groups, 'links': links, 'selection': [], 'participationVersion': 1}

async def run_one(pw, browser, dist, outdir, tag, name, scale):
    kind = name.split(':')[0]; scale = float(name.split(':')[1]) if ':' in name else scale
    st = State(); st.state = fixture(kind)
    prefix = outdir / 'screenshots' / (tag + '-' + name.replace(':', '_')); prefix.parent.mkdir(parents=True, exist_ok=True)
    row = {'tag': tag, 'scenario': name, 'kind': kind, 'scale': scale}
    with serve(dist, st) as url:
        ctx, page, errs = await open_page(pw, browser, url, (200, 110, scale), (1280, 720), wait_ms=3500)
        try:
            row['ready'] = await wait_board_ready(page)
            await page.wait_for_timeout(1200)
            dom0 = await page.evaluate(READ_JS); row['before'] = dom0; view = parse_view(dom0); vp = dom0['vp']; row['view'] = view; row['beforeState'] = json.loads(json.dumps(st.state))
            await page.screenshot(path=str(prefix) + '-before.png')
            if not view or not vp:
                row['error'] = 'no view/vp'; return row
            sc = view['scale']
            def screen(wx, wy): return [vp['x'] + view['x'] + wx * sc, vp['y'] + view['y'] + wy * sc]
            w, h = 1280, 720
            if kind == 'groups':
                p1 = screen(90 + 150, 120 + 110); p2 = screen(90 + 150, 120 + 110)
                await page.mouse.click(p1[0], p1[1]); await page.wait_for_timeout(500)
                row['afterClick'] = await page.evaluate(READ_JS)
                # drag c0001 from its body by +10,+10 screen (world +40,+40 at 0.25) -> stays in group, reorder
                await page.mouse.move(p1[0], p1[1]); await page.mouse.down()
                for i in range(1, 11): await page.mouse.move(p1[0] + i * 1, p1[1] + i * 1); await page.wait_for_timeout(16)
                await page.mouse.up(); await page.wait_for_timeout(700)
            elif kind == 'resize':
                p1 = screen(120 + 150, 130 + 110); await page.mouse.click(p1[0], p1[1]); await page.wait_for_timeout(600)
                row['afterClick'] = await page.evaluate(READ_JS)
                # SE corner L-shaped handle at card bottom-right screen coordinates
                corner = screen(120 + 300 - 2, 130 + 200 - 2)
                await page.mouse.move(corner[0], corner[1]); await page.mouse.down()
                for i in range(1, 9): await page.mouse.move(corner[0] + i * 2, corner[1] + i * 2); await page.wait_for_timeout(16)
                row['duringResize'] = await page.evaluate(READ_JS)
                await page.mouse.up(); await page.wait_for_timeout(700)
            elif kind == 'link':
                # select source c0001 (bottom card), then drag from its top connect-point toward target c0002
                p1 = screen(250 + 150, 350 + 110); await page.mouse.click(p1[0], p1[1]); await page.wait_for_timeout(600)
                row['afterClick'] = await page.evaluate(READ_JS)
                pts = await page.evaluate("() => [...document.querySelectorAll('[data-im=\"connect-point\"]')].map(e => { const r=e.getBoundingClientRect(); return {side:e.getAttribute('data-side'), x:r.left+r.width/2, y:r.top+r.height/2}; })")
                row['connectPoints'] = pts
                top = next((p for p in pts if p['side'] == 'top'), None)
                if top:
                    target = screen(250 + 150, 50 + 100)
                    await page.mouse.move(top['x'], top['y']); await page.mouse.down()
                    for i in range(1, 13): await page.mouse.move(top['x'] + (target[0] - top['x']) * i / 12, top['y'] + (target[1] - top['y']) * i / 12); await page.wait_for_timeout(16)
                    await page.screenshot(path=str(prefix) + '-draft.png'); await page.mouse.up(); await page.wait_for_timeout(800)
                row['afterUp'] = await page.evaluate(READ_JS)
            elif kind == 'space':
                # space + drag rectangle covering both cards (world x 100..860 y 110..360)
                a = screen(80, 100); b = screen(880, 370)
                await page.mouse.move(a[0], a[1]); await page.keyboard.down('Space'); await page.wait_for_timeout(120)
                await page.mouse.down()
                for i in range(1, 11): await page.mouse.move(a[0] + (b[0] - a[0]) * i / 10, a[1] + (b[1] - a[1]) * i / 10); await page.wait_for_timeout(16)
                await page.mouse.up(); await page.keyboard.up('Space'); await page.wait_for_timeout(700)
            elif kind == 'middle':
                p1 = screen(120 + 150, 130 + 110)
                await page.mouse.move(p1[0], p1[1]); await page.mouse.down(button='middle')
                for i in range(1, 9): await page.mouse.move(p1[0] + i * 4, p1[1] + i * 2); await page.wait_for_timeout(16)
                await page.mouse.up(button='middle'); await page.wait_for_timeout(500)
            elif kind == 'escape':
                p1 = screen(120 + 150, 130 + 110)
                await page.mouse.move(p1[0], p1[1]); await page.mouse.down()
                for i in range(1, 9): await page.mouse.move(p1[0] + i * 4, p1[1] + i * 2); await page.wait_for_timeout(16)
                await page.keyboard.press('Escape'); await page.wait_for_timeout(200)
                await page.mouse.up(); await page.wait_for_timeout(600)
            elif kind == 'scroll':
                p1 = screen(120 + 150, 130 + 110); await page.mouse.click(p1[0], p1[1]); await page.wait_for_timeout(500)
                row['afterClick'] = await page.evaluate(READ_JS)
                await page.mouse.move(p1[0], p1[1])
                await page.mouse.wheel(0, 300); await page.wait_for_timeout(900)
                row['afterWheelOut'] = await page.evaluate(READ_JS)
                await page.mouse.wheel(0, -300); await page.wait_for_timeout(900)
                row['afterWheelIn'] = await page.evaluate(READ_JS)
            elif kind == 'cards500':
                clicks = []; counts = []
                for i in range(500):
                    c = st.state['cards'][i]; sx, sy = screen(c['x'] + 40, c['y'] + 25)
                    await page.mouse.click(sx, sy)
                    await page.wait_for_timeout(4)
                    if i in (0, 1, 2, 100, 250, 499):
                        await page.wait_for_timeout(160)
                        d = await page.evaluate(READ_JS)
                        counts.append({'i': i + 1, 'domIds': [x['id'] for x in d['domCards']], 'selected': [x['id'] for x in d['domCards'] if x['selected']], 'painted': (d.get('lite') or {}).get('painted'), 'toolbar': [t.get('card') for t in d.get('toolbar', [])]})
                row['samples'] = counts
                await page.mouse.click(vp['x'] + vp['w'] - 40, vp['y'] + vp['h'] - 60); await page.wait_for_timeout(700)
            await page.wait_for_timeout(900)
            row['after'] = await page.evaluate(READ_JS); await page.screenshot(path=str(prefix) + '-after.png')
            await page.wait_for_timeout(1200)
            row['finalState'] = json.loads(json.dumps(st.state)); row['serverWrites'] = json.loads(json.dumps(st.saved, default=str)); row['errors'] = errs[:]
        except Exception as ex:
            row['exception'] = repr(ex); row['errors'] = errs[:]
            try: await page.screenshot(path=str(prefix) + '-error.png')
            except Exception: pass
        finally:
            await ctx.close()
        return row

async def run(dist, out, tag, names):
    from playwright.async_api import async_playwright
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    result = {'meta': {'tag': tag, 'dist': str(Path(dist).resolve()), 'browser': 'msedge headless (Playwright real mouse/keyboard)', 'startedAt': time.strftime('%Y-%m-%dT%H:%M:%S')}, 'rows': []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=find_edge(), headless=True, args=['--no-first-run', '--disable-dev-shm-usage'])
        result['meta']['browserVersion'] = browser.version
        for name in names:
            row = await run_one(pw, browser, Path(dist), out, tag, name, 0.25)
            result['rows'].append(row); (out / (tag + '-r1-extended.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
            a = row.get('after') or {}
            print(tag, name, 'ready', row.get('ready'), 'dom', [(c['id'], c['state']) for c in a.get('domCards', [])][:4], 'sel', (row.get('finalState') or {}).get('selection'), 'writes', [(w.get('method'), w.get('path').split('/')[-1], str((w.get('body') or {}).get('reason', ''))[:16]) for w in row.get('serverWrites') or []], 'errs', len(row.get('errors') or []), row.get('exception', ''), row.get('error', ''), flush=True)
        await browser.close()
    return result

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--dist', required=True, type=Path); ap.add_argument('--out', required=True, type=Path); ap.add_argument('--tag', default='T'); ap.add_argument('--scenarios', default='groups,resize,link,space,middle,escape,scroll,cards500')
    a = ap.parse_args()
    r = asyncio.run(run(a.dist, a.out, a.tag, [x.strip() for x in a.scenarios.split(',') if x.strip()]))
    print(json.dumps({'rows': len(r['rows']), 'out': str(a.out)}, ensure_ascii=False))