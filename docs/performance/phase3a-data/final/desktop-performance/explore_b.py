# -*- coding: utf-8 -*-
"""Explore real Tauri interactive board DOM/API for Agent-B harness design (non-formal)."""
import sys, os, json, time, shutil, traceback, datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
from playwright.sync_api import sync_playwright

OUT = H.DESKTOP / 'explore-B.json'
RUN = H.DESKTOP / 'run-B-explore'
res = {'started': H.now_iso(), 'steps': [], 'errors': []}
def save(): OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): res['steps'].append({'t': H.now_iso(), 'msg': msg, **kw}); print(msg, json.dumps(kw, ensure_ascii=False)[:800], flush=True); save()

srv = None; pw = None; browser = None; proc = None
try:
    if RUN.exists(): shutil.rmtree(RUN)
    RUN.mkdir(parents=True, exist_ok=True)
    srv = H.start_fake_provider(8734)
    proc, state = H.launch(H.NATIVE['B'], RUN / 'data', RUN / 'webview', 9333)
    res['state'] = state; save(); log('launched', pid=proc.pid)
    H.wait_cdp(9333, timeout=60, proc=proc)
    pw = sync_playwright().start(); browser, pages = H.connect_page(pw, 9333, timeout=30); page = pages[0]
    errs = []; page.on('pageerror', lambda e: errs.append(str(e)[:300]))
    page.wait_for_function("()=>document.querySelector('#composer-input')||document.querySelector('[data-im=\"board\"]')", timeout=30000)
    page.wait_for_timeout(1000)
    api = H.BackendAPI(page)
    # seed onboarding/credential
    try:
        created = api.req('/api/credentials', {'provider': 'custom', 'endpoint': 'http://127.0.0.1:8734/v1', 'secret': 'sk-qio-synthetic-local-only', 'default_model': 'fake-model', 'tags': ['main-loop']})
        kid = created.get('key_id') or created.get('id') or (created.get('credential') or {}).get('id')
        if kid: api.req('/api/models/default', {'credential_id': kid, 'model_id': 'fake-model'})
    except Exception as ex: log('cred_err', err=str(ex)[:300])
    for pth, body in [('seen', {}), ('complete', {}), ('hint', {'dismissed': True})]:
        try: api.req('/api/onboarding/' + pth, body)
        except Exception as ex: log('onboard_err', pth=pth, err=str(ex)[:200])
    page.reload(); page.wait_for_function("()=>document.querySelector('#composer-input')?.offsetWidth>0", timeout=30000); page.wait_for_timeout(800)
    st = api.req('/api/interactive/boards/board_default/state')
    res['initial_state'] = st; log('initial_state', keys=list(st.keys()), state_keys=list((st.get('state') or {}).keys()), board=st.get('board'), seq=st.get('seq'))
    # seed a small board: 3 cards, 1 group of 2 cards, 1 link
    stamp = '2026-01-01T00:00:00.000Z'
    cards = []
    for i in range(3):
        cards.append({'id': 'c%04d' % (i+1), 'kind': 'text', 'content': '第 %d 张合成卡片：Windows 桌面验收固定数据。' % (i+1), 'meta': {'name': '合成卡 %04d' % (i+1)}, 'x': 80 + i*300, 'y': 120, 'w': 240, 'h': 150, 'checked': False, 'hidden': False, 'participation': 'excluded', 'version': 1, 'folded': False, 'bookmarked': False, 'deleted': False, 'createdAt': stamp, 'updatedAt': stamp})
    groups = [{'id': 'g0001', 'name': '合成组 01', 'defaultName': False, 'ordered': False, 'x': 0, 'y': 0, 'w': 1, 'h': 1, 'members': ['c0001', 'c0002'], 'deleted': False, 'createdAt': stamp, 'updatedAt': stamp, 'version': 1}]
    links = [{'id': 'l0001', 'src': 'c0001', 'dst': 'c0003', 'direction': False, 'meaning': '合成关系', 'deleted': False, 'createdAt': stamp, 'updatedAt': stamp, 'version': 1}]
    state_obj = {'boardId': 'board_default', 'seq': int(st.get('seq') or 0), 'updatedAt': stamp, 'cards': cards, 'groups': groups, 'links': links, 'selection': [], 'participationVersion': 1}
    put = api.req('/api/interactive/boards/board_default/state', {'state': state_obj, 'reason': 'agent-b-explore-seed'}, method='PUT')
    res['put'] = put; log('seeded', put_keys=list(put.keys()) if isinstance(put, dict) else None, seq=put.get('seq') if isinstance(put, dict) else None)
    st2 = api.req('/api/interactive/boards/board_default/state')
    res['seeded_state'] = st2; log('seeded_state', cards=len(st2['state']['cards']), groups=len(st2['state']['groups']), links=len(st2['state']['links']), seq=st2.get('seq'), board=st2.get('board'))
    # navigate to interactive via mode button
    page.locator('[data-target-mode="interactive"]').click()
    page.wait_for_function("()=>document.querySelector('[data-im=\"board\"]')", timeout=30000)
    page.wait_for_timeout(1500)
    res['boards_after_enter'] = api.req('/api/interactive/boards')
    log('boards_after_enter', boards=res['boards_after_enter'])
    # topic-bound board is the actual interactive board; seed that board and reload
    blist = res['boards_after_enter'].get('boards', [])
    target_bid = next((b['id'] for b in blist if b['id'] != 'board_default'), 'board_default')
    res['target_board'] = target_bid
    cur = api.req('/api/interactive/boards/%s/state' % target_bid)
    state_obj['boardId'] = target_bid; state_obj['seq'] = int(cur.get('seq') or 0)
    put2 = api.req('/api/interactive/boards/%s/state' % target_bid, {'state': state_obj, 'reason': 'agent-b-explore-seed'}, method='PUT')
    res['put_target'] = put2; log('seeded_target', board=target_bid, seq=put2.get('seq'))
    page.reload(); page.wait_for_function("()=>document.querySelector('[data-im=\"board\"]')", timeout=30000)
    page.wait_for_function("()=>document.querySelectorAll('[data-im=\"card\"]').length>=3", timeout=30000)
    page.wait_for_timeout(1500)
    res['interactive_url'] = page.url
    res['interactive_dom'] = page.evaluate("""()=>{
      const q=s=>document.querySelector(s); const rect=e=>{if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}};
      const vp=q('.board-viewport'), sf=q('.board-surface'), tb=q('[data-im=\"board-toolbar\"]');
      return {url:location.href, hash:location.hash, bodyHead:document.body.innerText.slice(0,500), viewport:rect(vp), surface:rect(sf), surfaceStyle:sf?sf.getAttribute('style'):null, surfaceTransform:sf?getComputedStyle(sf).transform:null, toolbar:rect(tb), toolbarStyle:tb?tb.getAttribute('style'):null, cards:[...document.querySelectorAll('[data-im=\"card\"]')].map(e=>({id:e.getAttribute('data-card-id'), rect:rect(e), style:e.getAttribute('style'), cls:e.className})), groups:[...document.querySelectorAll('[data-im=\"group\"]')].map(e=>({id:e.getAttribute('data-group-id'), rect:rect(e), cls:e.className})), groupHandles:[...document.querySelectorAll('[data-im=\"group-drag-handle\"]')].map(e=>({rect:rect(e), html:e.outerHTML.slice(0,300)})), links:[...document.querySelectorAll('g[data-link-id], path.line')].map(e=>({tag:e.tagName, id:e.getAttribute('data-link-id'), d:e.getAttribute('d'), cls:e.getAttribute('class')})), buttons:[...document.querySelectorAll('button')].slice(0,60).map(b=>({aria:b.getAttribute('aria-label'), text:b.textContent.trim().slice(0,20), rect:rect(b)})).filter(b=>b.aria||b.text)};
    }""")
    log('interactive_dom', viewport=res['interactive_dom']['viewport'], surface=res['interactive_dom']['surface'], surfaceStyle=res['interactive_dom']['surfaceStyle'], cards=len(res['interactive_dom']['cards']), groups=len(res['interactive_dom']['groups']), links=len(res['interactive_dom']['links']))
    H.SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(H.SHOTS / 'explore-B-board.png')); res['shot_board'] = str(H.SHOTS / 'explore-B-board.png')
    # try drag card c0001
    c = res['interactive_dom']['cards'][0]['rect']; cx = c['x'] + c['w']/2; cy = c['y'] + c['h']/2
    log('drag_card_start', cx=cx, cy=cy)
    page.mouse.move(cx, cy); page.wait_for_timeout(100); page.mouse.down(); page.wait_for_timeout(80)
    for i in range(1, 11): page.mouse.move(cx + 12*i, cy + 6*i); page.wait_for_timeout(16)
    page.mouse.up(); page.wait_for_timeout(600)
    res['after_drag_card'] = page.evaluate("()=>{const e=document.querySelector('[data-im=\"card\"][data-card-id=\"c0001\"]'); const r=e.getBoundingClientRect(); return {rect:{x:r.x,y:r.y,w:r.width,h:r.height}, style:e.getAttribute('style'), cls:e.className, notice:document.querySelector('[data-im=\"canvas-notice\"]')?.innerText||null}}")
    log('after_drag_card', **res['after_drag_card'])
    st3 = api.req('/api/interactive/boards/board_default/state'); res['state_after_drag'] = {'seq': st3.get('seq'), 'cards': [{k:c.get(k) for k in ('id','x','y','w','h')} for c in st3['state']['cards']], 'groups': st3['state']['groups']}
    log('state_after_drag', seq=st3.get('seq'), cards=[(c['id'], c['x'], c['y']) for c in st3['state']['cards']])
    # try group drag via handle
    gh = res['interactive_dom']['groupHandles'][0]['rect']; gx = gh['x'] + gh['w']/2; gy = gh['y'] + gh['h']/2
    log('group_handle', rect=gh, gx=gx, gy=gy)
    page.mouse.move(gx, gy); page.wait_for_timeout(100); page.mouse.down(); page.wait_for_timeout(80)
    for i in range(1, 11): page.mouse.move(gx + 8*i, gy - 4*i); page.wait_for_timeout(16)
    page.mouse.up(); page.wait_for_timeout(600)
    st4 = api.req('/api/interactive/boards/board_default/state'); res['state_after_group_drag'] = {'seq': st4.get('seq'), 'cards': [(c['id'], c['x'], c['y']) for c in st4['state']['cards']], 'groups': [(g['id'], g['x'], g['y'], g['w'], g['h'], g['members']) for g in st4['state']['groups']]}
    log('state_after_group_drag', seq=st4.get('seq'), cards=res['state_after_group_drag']['cards'], groups=res['state_after_group_drag']['groups'])
    # pan on blank viewport point
    vp = res['interactive_dom']['viewport']
    pt = page.evaluate("""()=>{const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(let y=r.top+30;y<r.bottom-80;y+=10){for(let x=r.left+30;x<r.right-80;x+=10){const e=document.elementFromPoint(x,y); if(e===vp||(e&&e.classList&&(e.classList.contains('board-viewport')||e.classList.contains('board-surface')))) return {x,y};}} return null;}""")
    res['pan_point'] = pt; log('pan_point', pt=pt)
    before = page.evaluate("()=>document.querySelector('.board-surface').getAttribute('style')")
    page.mouse.move(pt['x'], pt['y']); page.mouse.down(); page.mouse.move(pt['x']+90, pt['y']+55, steps=8); page.mouse.up(); page.wait_for_timeout(500)
    after = page.evaluate("()=>document.querySelector('.board-surface').getAttribute('style')")
    res['pan'] = {'before': before, 'after': after}; log('pan', before=before, after=after)
    # wheel zoom
    page.mouse.move(vp['x']+vp['w']/2, vp['y']+vp['h']/2); page.wait_for_timeout(100)
    for i in range(6): page.mouse.wheel(0, -120 if i < 3 else 120); page.wait_for_timeout(30)
    page.wait_for_timeout(500)
    res['after_zoom'] = page.evaluate("()=>({style:document.querySelector('.board-surface').getAttribute('style'), transform:getComputedStyle(document.querySelector('.board-surface')).transform})")
    log('after_zoom', **res['after_zoom'])
    page.screenshot(path=str(H.SHOTS / 'explore-B-after-ops.png')); res['shot_after'] = str(H.SHOTS / 'explore-B-after-ops.png')
    # back to conversation
    page.locator('[data-target-mode="conversation"]').click(); page.wait_for_function("()=>document.querySelector('#composer-input')?.offsetWidth>0", timeout=15000); page.wait_for_timeout(500)
    res['back_conversation'] = page.evaluate("()=>({hash:location.hash, composer:!!document.querySelector('#composer-input'), bodyHead:document.body.innerText.slice(0,200)})")
    log('back_conversation', **res['back_conversation'])
    # settings
    page.locator('button[aria-label="设置"]').first.click(); page.wait_for_selector('[data-testid="settings-back"]', timeout=15000); page.wait_for_timeout(500)
    res['settings'] = page.evaluate("()=>({hash:location.hash, back:!!document.querySelector('[data-testid=\"settings-back\"]'), bodyHead:document.body.innerText.slice(0,300)})")
    log('settings', **res['settings'])
    page.screenshot(path=str(H.SHOTS / 'explore-B-settings.png'))
    page.locator('[data-testid="settings-back"]').first.click(); page.wait_for_function("()=>document.querySelector('#composer-input')?.offsetWidth>0", timeout=15000); page.wait_for_timeout(500)
    res['back_from_settings'] = page.evaluate("()=>({hash:location.hash, composer:!!document.querySelector('#composer-input')})")
    log('back_from_settings', **res['back_from_settings'])
    res['page_errors'] = errs; res['ok'] = True
except Exception as ex:
    res['errors'].append(traceback.format_exc()[-3000:]); print('ERROR', res['errors'][-1], flush=True)
finally:
    save()
    try:
        if browser: browser.close()
    except Exception: pass
    try:
        if pw: pw.stop()
    except Exception: pass
    if proc is not None:
        try: print('killed', H.kill_tree(proc.pid))
        except Exception as e: print('kill err', e)
    if srv is not None: srv.shutdown(); srv.server_close()
    res['finished'] = H.now_iso(); save()
print('EXPLORE_OK' if res.get('ok') else 'EXPLORE_FAILED')