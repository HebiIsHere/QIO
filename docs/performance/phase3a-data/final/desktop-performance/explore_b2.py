# -*- coding: utf-8 -*-
"""Explore 2: wheel delivery, autosave timing, group drag on real Tauri B (non-formal)."""
import sys, os, json, time, shutil, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
from playwright.sync_api import sync_playwright
OUT = H.DESKTOP / 'explore-B2.json'; RUN = H.DESKTOP / 'run-B-explore'
res = {'started': H.now_iso(), 'steps': [], 'errors': []}
def save(): OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): res['steps'].append({'t': H.now_iso(), 'msg': msg, **kw}); print(msg, json.dumps(kw, ensure_ascii=False)[:900], flush=True); save()
srv=None; pw=None; browser=None; proc=None
try:
    srv = H.start_fake_provider(8734)
    proc, state = H.launch(H.NATIVE['B'], RUN / 'data', RUN / 'webview', 9333)
    res['state'] = state; log('launched', pid=proc.pid)
    H.wait_cdp(9333, timeout=60, proc=proc)
    pw = sync_playwright().start(); browser, pages = H.connect_page(pw, 9333, timeout=30); page = pages[0]
    errs=[]; page.on('pageerror', lambda e: errs.append(str(e)[:300]))
    page.wait_for_function("()=>document.querySelector('#composer-input')||document.querySelector('[data-im=\"board\"]')", timeout=30000); page.wait_for_timeout(1200)
    api = H.BackendAPI(page)
    res['url'] = page.url; res['hash'] = page.evaluate('()=>location.hash')
    if not page.evaluate("()=>!!document.querySelector('[data-im=\"board\"]')"):
        page.locator('[data-target-mode="interactive"]').click(); page.wait_for_function("()=>document.querySelector('[data-im=\"board\"]')", timeout=30000)
    page.wait_for_function("()=>document.querySelectorAll('[data-im=\"card\"]').length>=3", timeout=30000); page.wait_for_timeout(1500)
    boards = api.req('/api/interactive/boards'); res['boards'] = boards; log('boards', boards=boards)
    bid = next((b['id'] for b in boards['boards'] if b['id'] != 'board_default'), 'board_default'); res['bid']=bid
    st = api.req('/api/interactive/boards/%s/state' % bid); res['state_before'] = {'seq': st.get('seq'), 'cards': [(c['id'], c['x'], c['y']) for c in st['state']['cards']], 'groups': [(g['id'], g['x'], g['y'], g['w'], g['h'], g['members']) for g in st['state']['groups']]}; log('state_before', **res['state_before'])
    dom = page.evaluate("""()=>{const rect=e=>{if(!e)return null;const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}}; const vp=document.querySelector('.board-viewport'), sf=document.querySelector('.board-surface'); return {viewport:rect(vp), surface:rect(sf), style:sf.getAttribute('style'), cards:[...document.querySelectorAll('[data-im=\"card\"]')].map(e=>({id:e.getAttribute('data-card-id'),rect:rect(e),style:e.getAttribute('style')})), groups:[...document.querySelectorAll('[data-im=\"group\"]')].map(e=>({id:e.getAttribute('data-group-id'),rect:rect(e),style:e.getAttribute('style')})), handles:[...document.querySelectorAll('[data-im=\"group-drag-handle\"]')].map(e=>({rect:rect(e),html:e.outerHTML.slice(0,250)}))};}""")
    res['dom_before'] = dom; log('dom_before', viewport=dom['viewport'], surface=dom['surface'], style=dom['style'], cards=[(c['id'],c['rect']) for c in dom['cards']], groups=[(g['id'],g['rect']) for g in dom['groups']], handles=dom['handles'])
    # wheel event instrumentation
    page.evaluate("""()=>{window.__wheelLog=[]; window.addEventListener('wheel',e=>{window.__wheelLog.push({t:performance.now(),dy:e.deltaY,dx:e.deltaX,mode:e.deltaMode,target:e.target.className||e.target.tagName,defaultPrevented:e.defaultPrevented});},true);}""")
    vp = dom['viewport']; cx = vp['x']+vp['w']/2; cy = vp['y']+vp['h']/2
    page.mouse.move(cx, cy); page.wait_for_timeout(150)
    page.mouse.wheel(0, -120); page.wait_for_timeout(300)
    res['after_wheel_playwright'] = page.evaluate("()=>({style:document.querySelector('.board-surface').getAttribute('style'), log:window.__wheelLog.slice(-5)})"); log('after_wheel_playwright', **res['after_wheel_playwright'])
    # direct CDP wheel
    cdp = page.context.new_cdp_session(page)
    cdp.send('Input.dispatchMouseEvent', {'type':'mouseWheel','x':cx,'y':cy,'deltaX':0,'deltaY':-120,'modifiers':0})
    page.wait_for_timeout(300)
    res['after_wheel_cdp'] = page.evaluate("()=>({style:document.querySelector('.board-surface').getAttribute('style'), log:window.__wheelLog.slice(-5)})"); log('after_wheel_cdp', **res['after_wheel_cdp'])
    # try wheel at another blank point (left-bottom)
    page.mouse.move(vp['x']+60, vp['y']+vp['h']-120); page.wait_for_timeout(100); page.mouse.wheel(0, -120); page.wait_for_timeout(300)
    res['after_wheel_other'] = page.evaluate("()=>({style:document.querySelector('.board-surface').getAttribute('style'), log:window.__wheelLog.slice(-5)})"); log('after_wheel_other', **res['after_wheel_other'])
    # drag card c0003 (not in group) and poll state
    c3 = next(c for c in dom['cards'] if c['id']=='c0003'); r=c3['rect']; x=r['x']+r['w']/2; y=r['y']+r['h']/2
    page.mouse.move(x,y); page.wait_for_timeout(100); page.mouse.down(); page.wait_for_timeout(60)
    for i in range(1,11): page.mouse.move(x+10*i, y+5*i); page.wait_for_timeout(16)
    page.mouse.up(); t_up=time.time(); log('drag_c0003_up', x=x, y=y)
    seqs=[]
    for k in range(20):
        page.wait_for_timeout(250); s=api.req('/api/interactive/boards/%s/state' % bid); seqs.append({'dt':round(time.time()-t_up,2),'seq':s.get('seq'),'c3':[(c['x'],c['y']) for c in s['state']['cards'] if c['id']=='c0003']})
        if s.get('seq',0) > st.get('seq',0): break
    res['drag_poll'] = seqs; log('drag_poll', seqs=seqs)
    res['after_drag_dom'] = page.evaluate("()=>{const e=document.querySelector('[data-im=\"card\"][data-card-id=\"c0003\"]'); const r=e.getBoundingClientRect(); return {rect:{x:r.x,y:r.y,w:r.width,h:r.height}, style:e.getAttribute('style'), notice:document.querySelector('[data-im=\"canvas-notice\"]')?.innerText||null}}"); log('after_drag_dom', **res['after_drag_dom'])
    # group drag via handle
    gh = page.evaluate("()=>{const e=document.querySelector('[data-im=\"group-drag-handle\"]'); const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};}")
    gx=gh['x']+gh['w']/2; gy=gh['y']+gh['h']/2; log('group_handle', gh=gh)
    page.mouse.move(gx,gy); page.wait_for_timeout(100); page.mouse.down(); page.wait_for_timeout(80)
    for i in range(1,11): page.mouse.move(gx+8*i, gy-4*i); page.wait_for_timeout(16)
    page.mouse.up(); t_up2=time.time(); log('group_drag_up')
    seqs2=[]
    for k in range(20):
        page.wait_for_timeout(250); s=api.req('/api/interactive/boards/%s/state' % bid); seqs2.append({'dt':round(time.time()-t_up2,2),'seq':s.get('seq'),'cards':[(c['id'],c['x'],c['y']) for c in s['state']['cards']],'groups':[(g['id'],g['x'],g['y']) for g in s['state']['groups']]})
        if s.get('seq',0) > seqs[-1]['seq']: break
    res['group_poll'] = seqs2; log('group_poll', seqs=seqs2[-3:])
    res['after_group_dom'] = page.evaluate("()=>{const rect=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}}; return {cards:[...document.querySelectorAll('[data-im=\"card\"]')].map(e=>({id:e.getAttribute('data-card-id'),rect:rect(e)})), groups:[...document.querySelectorAll('[data-im=\"group\"]')].map(e=>({id:e.getAttribute('data-group-id'),rect:rect(e)})), notice:document.querySelector('[data-im=\"canvas-notice\"]')?.innerText||null}}"); log('after_group_dom', **res['after_group_dom'])
    res['page_errors']=errs; res['ok']=True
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
    res['finished']=H.now_iso(); save()
print('EXPLORE2_OK' if res.get('ok') else 'EXPLORE2_FAILED')