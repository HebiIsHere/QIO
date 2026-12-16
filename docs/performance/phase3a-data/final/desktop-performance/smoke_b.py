# -*- coding: utf-8 -*-
"""B1 smoke: launch isolated Tauri Release B, verify real WebView2, backend, CDP, seed."""
import sys, os, json, time, shutil, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
from playwright.sync_api import sync_playwright

OUT = H.DESKTOP / 'smoke-B.json'
RUN = H.DESKTOP / 'run-B-smoke'
res = {'started': H.now_iso(), 'steps': [], 'errors': []}
def save(): OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): res['steps'].append({'t': H.now_iso(), 'msg': msg, **kw}); print(msg, json.dumps(kw, ensure_ascii=False)[:500], flush=True); save()

srv = None; pw = None; browser = None; proc = None; state = None
try:
    # cleanup old smoke dirs only (verified fixed paths under Agent-B)
    for d in (RUN,):
        if d.exists(): shutil.rmtree(d)
    RUN.mkdir(parents=True, exist_ok=True)
    srv = H.start_fake_provider(8734)
    log('fake_provider_started', port=8734)
    proc, state = H.launch(H.NATIVE['B'], RUN / 'data', RUN / 'webview', 9333)
    res['state'] = state; save()
    log('launched', pid=proc.pid)
    ver = H.wait_cdp(9333, timeout=60, proc=proc)
    res['cdp_version'] = ver; log('cdp_ready', Browser=ver.get('Browser'))
    pw = sync_playwright().start()
    browser, pages = H.connect_page(pw, 9333, timeout=30)
    page = pages[0]
    page_errors = []
    page.on('pageerror', lambda e: page_errors.append(str(e)[:300]))
    res['url'] = page.url; res['title'] = page.title()
    page.wait_for_function("()=>document.querySelector('#composer-input')||document.querySelector('[data-im=\"board\"]')||document.body.innerText.length>0", timeout=30000)
    page.wait_for_timeout(1500)
    res['ua'] = page.evaluate('()=>navigator.userAgent')
    res['window'] = page.evaluate('()=>({w:innerWidth,h:innerHeight,dpr:devicePixelRatio,outerW:outerWidth,outerH:outerHeight})')
    res['bodyHead'] = page.evaluate('()=>document.body.innerText.slice(0,1200)')
    res['domSummary'] = page.evaluate("()=>({buttons:[...document.querySelectorAll('button')].slice(0,40).map(b=>b.get Frequent? '': '')})") if False else None
    res['domSummary'] = page.evaluate("()=>({modeBtn: !!document.querySelector('#composer-mode-switch'), composer: !!document.querySelector('#composer-input'), cards: document.querySelectorAll('[data-im=card]').length, board: document.querySelectorAll('[data-im=board]').length, buttons:[...document.querySelectorAll('button')].slice(0,50).map(b=>b.getAttribute('aria-label')||b.textContent.trim().slice(0,20)).filter(Boolean) })")
    log('dom_ready', url=res['url'], title=res['title'], window=res['window'])
    api = H.BackendAPI(page)
    res['backend'] = {'port': api.port, 'has_token': bool(api.token)}
    log('backend_connected', port=api.port)
    # onboarding seed: create local credential pointed at fake provider, dismiss onboarding
    seed = {}
    try:
        creds = api.req('/api/credentials')
        seed['existing_creds'] = len(creds.get('credentials', creds if isinstance(creds, list) else [])) if isinstance(creds, (dict, list)) else None
    except Exception as ex: seed['creds_err'] = str(ex)[:200]
    try:
        created = api.req('/api/credentials', {'provider': 'custom', 'endpoint': 'http://127.0.0.1:8734/v1', 'secret': 'sk-qio-synthetic-local-only', 'default_model': 'fake-model', 'tags': ['main-loop']})
        seed['created_keys'] = list(created.keys()) if isinstance(created, dict) else None
        kid = created.get('key_id') or created.get('id') or (created.get('credential') or {}).get('id')
        if kid: api.req('/api/models/default', {'credential_id': kid, 'model_id': 'fake-model'})
    except Exception as ex: seed['cred_err'] = str(ex)[:300]
    for pth, body in [('seen', {}), ('complete', {}), ('hint', {'dismissed': True})]:
        try: seed['onboard_' + pth] = bool(api.req('/api/onboarding/' + pth, body))
        except Exception as ex: seed['onboard_' + pth + '_err'] = str(ex)[:150]
    res['seed'] = seed; log('seed_done', seed=seed)
    try:
        boards = api.req('/api/interactive/boards'); res['boards'] = boards
        log('boards_listed', n=len(boards.get('boards', [])) if isinstance(boards, dict) else None)
    except Exception as ex: res['boards_err'] = str(ex)[:300]
    page.reload(); page.wait_for_timeout(2500)
    res['after_reload'] = page.evaluate("()=>({hash:location.hash, bodyHead:document.body.innerText.slice(0,600), mode:!!document.querySelector('#composer-mode-switch'), composer:!!document.querySelector('#composer-input')})")
    log('reloaded', hash=res['after_reload']['hash'])
    # save screenshot
    H.SHOTS.mkdir(parents=True, exist_ok=True)
    shot = H.SHOTS / 'smoke-B-start.png'; page.screenshot(path=str(shot)); res['screenshot'] = str(shot)
    res['page_errors'] = page_errors; log('screenshot_saved', path=str(shot))
    res['ok'] = True
except Exception as ex:
    res['errors'].append(traceback.format_exc()[-2000:]); print('ERROR', res['errors'][-1], flush=True)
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
print('SMOKE_OK' if res.get('ok') else 'SMOKE_FAILED')