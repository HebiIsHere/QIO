# -*- coding: utf-8 -*-
"""Agent-B B7 visual capture on real Tauri Release WebView2: B/T screenshots + geometry + pixel stats."""
import argparse, sys, os, json, time, traceback, datetime, re, math
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
import qio_datasets as DS
import qio_formal as F
sys.path.insert(0, r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/runtime')
from performance_lock import PerformanceLock
try:
    from PIL import Image
    import numpy as np
except Exception as ex:
    Image = None; np = None
ap = argparse.ArgumentParser()
ap.add_argument('--versions', default='B,T')
ap.add_argument('--datasets', default='D1,D2,D3')
ap.add_argument('--out', default=str(H.PERF / 'visual-BT.json'))
ap.add_argument('--shots', default=str(H.SHOTS))
a = ap.parse_args(); OUT = Path(a.out); OUT.parent.mkdir(parents=True, exist_ok=True); SHOTS = Path(a.shots); SHOTS.mkdir(parents=True, exist_ok=True)
FORMAL = H.DESKTOP / 'formal'; FORMAL.mkdir(parents=True, exist_ok=True)
data = {'meta': {'schemaVersion': 1, 'agent': 'Agent-B', 'mode': 'visual', 'startedAt': F.now_iso(), 'versions': a.versions.split(','), 'datasets': a.datasets.split(','), 'screenshotsDir': str(SHOTS), 'note': 'Screenshots are CDP page.screenshot captures of the real Tauri Release WebView2 page at 1200x800 CSS px DPR2 (2400x1600 px). Visual inspection separate from formal timing.'}, 'samples': [], 'comparisons': [], 'errors': []}
def save(): OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): print(msg, json.dumps(kw, ensure_ascii=False)[:700], flush=True)
save()
port_counter = [0]
def next_port(): port_counter[0] += 1; return 9900 + (port_counter[0] % 90)
def pixel_stats(path):
    if Image is None or np is None: return {'available': False}
    try:
        im = Image.open(path).convert('RGB'); arr = np.asarray(im).astype(np.int16)
        nonwhite = float(((arr < 245).any(axis=2)).mean()); dark = float(((arr < 128).any(axis=2)).mean())
        return {'available': True, 'width': im.width, 'height': im.height, 'meanRgb': [round(float(x), 2) for x in arr.mean(axis=(0,1))], 'stdRgb': [round(float(x), 2) for x in arr.std(axis=(0,1))], 'nonWhiteFraction': round(nonwhite, 5), 'darkFraction': round(dark, 5), 'whiteScreen': bool(nonwhite < 0.01)}
    except Exception as ex: return {'available': False, 'error': str(ex)[:200]}
def geometry(page):
    return page.evaluate("""()=>{
      const rect=e=>{if(!e)return null;const r=e.getBoundingClientRect();return {x:Math.round(r.x*100)/100,y:Math.round(r.y*100)/100,w:Math.round(r.width*100)/100,h:Math.round(r.height*100)/100}};
      const vp=document.querySelector('.board-viewport'), sf=document.querySelector('.board-surface'), tb=document.querySelector('[data-im=\"board-toolbar\"]');
      const cards=[...document.querySelectorAll('[data-im=\"card\"]')].map(e=>({id:e.getAttribute('data-card-id'),rect:rect(e),style:e.getAttribute('style')}));
      const groups=[...document.querySelectorAll('[data-im=\"group\"]')].map(e=>({id:e.getAttribute('data-group-id'),rect:rect(e),style:e.getAttribute('style')}));
      const paths=[...document.querySelectorAll('path.line')].slice(0,30).map(e=>({d:e.getAttribute('d'),cls:e.getAttribute('class')}));
      const cardToolbar=document.querySelector('[data-im=\"card-toolbar\"]'); const host=document.querySelector('[data-im=\"card-toolbar-host\"]');
      return {url:location.href, hash:location.hash, bodyHead:document.body.innerText.slice(0,300), viewport:rect(vp), surface:rect(sf), surfaceStyle:sf?sf.getAttribute('style'):null, surfaceTransform:sf?getComputedStyle(sf).transform:null, toolbar:rect(tb), toolbarStyle:tb?tb.getAttribute('style'):null, cardToolbar:rect(cardToolbar), cardToolbarHost:rect(host), cardToolbarHostOwner:host?host.getAttribute('data-owner-card-id'):null, cards, groups, paths, counts:{cards:cards.length,groups:groups.length,linkPaths:paths.length,linkGroups:document.querySelectorAll('g[data-link-id]').length}, images:document.images.length, completeImages:[...document.images].filter(i=>i.complete&&i.naturalWidth>0).length};
    }""")
def link_endpoint_check(geom):
    cards = geom.get('cards', []); paths = geom.get('paths', [])
    if not cards or not paths: return {'available': False}
    def dist_to_rect(px, py, r):
        dx = max(r['x'] - px, 0, px - (r['x'] + r['w'])); dy = max(r['y'] - py, 0, py - (r['y'] + r['h'])); return math.hypot(dx, dy)
    out = []
    for p in paths[:20]:
        nums = [float(x) for x in re.findall(r'-?\d+(?:\.\d+)?', p.get('d') or '')]
        if len(nums) < 4: continue
        pts = [(nums[0], nums[1]), (nums[-2], nums[-1])]
        ds = [min(dist_to_rect(px, py, c['rect']) for c in cards) for px, py in pts]
        out.append({'dHead': (p.get('d') or '')[:80], 'endpointDistances': [round(x, 2) for x in ds]})
    if not out: return {'available': False}
    allv = [v for x in out for v in x['endpointDistances']]
    return {'available': True, 'checkedPaths': len(out), 'maxEndpointDistancePx': round(max(allv), 2), 'medianEndpointDistancePx': round(sorted(allv)[len(allv)//2], 2), 'samples': out[:5]}
def capture(page, version, name, shots):
    p = shots / (name + '-' + version + '.png'); page.screenshot(path=str(p), timeout=20000)
    st = pixel_stats(p); shots_map = shots; return {'name': name, 'path': str(p), 'pixel': st}
def run_version(version, datasets, fake, shots):
    out = {'version': version, 'startedAt': F.now_iso(), 'datasets': {}, 'errors': []}
    for dname in datasets:
        ds = DS.build_dataset(dname); s = F.Session(version, FORMAL / ('data-' + version), FORMAL / ('webview-' + version), next_port(), fake)
        r = {'dataset': dname, 'shots': [], 'geometry': {}, 'errors': []}
        try:
            s.start(); bid = F.find_board_id(s); reset = s.reset_board(ds, bid, None); s.board_id = bid; s.set_view(bid, ds['view']); r['mount'] = s.enter_interactive(ds); s.install_saves(); s.page.wait_for_timeout(400)
            r['shots'].append(capture(s.page, version, dname + '-board', shots)); r['geometry']['initial'] = geometry(s.page); r['geometry']['initial']['linkEndpointCheck'] = link_endpoint_check(r['geometry']['initial'])
            log('VISUAL', version=version, dataset=dname, stage='board', counts=r['geometry']['initial']['counts'], pixel=r['shots'][-1]['pixel'])
            if dname == 'D3':
                # single card drag mid-process
                target = s.find_card(['c0001','c0002','c0003','c0004'])
                if not target: raise RuntimeError('no visible card for visual drag')
                x, y = target['x'], target['y']; s.page.mouse.move(x, y); s.page.wait_for_timeout(100); s.page.mouse.down(); s.page.wait_for_timeout(30)
                for i in range(1, 6): s.page.mouse.move(x - 6*i, y - 4*i); s.page.wait_for_timeout(16)
                r['shots'].append(capture(s.page, version, 'D3-dragcard-mid', shots)); r['geometry']['dragcardMid'] = geometry(s.page)
                for i in range(6, 11): s.page.mouse.move(x - 6*i, y - 4*i); s.page.wait_for_timeout(16)
                s.page.mouse.up(); s.page.wait_for_timeout(100); r['saveAfterDrag'] = s.wait_save_idle(timeout=10000, require_issued=True); s.page.wait_for_timeout(300)
                r['shots'].append(capture(s.page, version, 'D3-after-dragcard', shots)); r['geometry']['afterDragCard'] = geometry(s.page)
                # group drag mid-process
                g = s.find_group()
                if not g: raise RuntimeError('no visible group for visual drag')
                gx, gy = g['x'], g['y']; s.page.mouse.move(gx, gy); s.page.wait_for_timeout(100); s.page.mouse.down(); s.page.wait_for_timeout(30)
                for i in range(1, 6): s.page.mouse.move(gx - 6*i, gy - 4*i); s.page.wait_for_timeout(16)
                r['shots'].append(capture(s.page, version, 'D3-draggroup-mid', shots)); r['geometry']['dragGroupMid'] = geometry(s.page)
                for i in range(6, 11): s.page.mouse.move(gx - 6*i, gy - 4*i); s.page.wait_for_timeout(16)
                s.page.mouse.up(); s.page.wait_for_timeout(100); r['saveAfterGroupDrag'] = s.wait_save_idle(timeout=10000, require_issued=True); s.page.wait_for_timeout(300)
                r['shots'].append(capture(s.page, version, 'D3-after-groupdrag', shots)); r['geometry']['afterGroupDrag'] = geometry(s.page); r['geometry']['afterGroupDrag']['linkEndpointCheck'] = link_endpoint_check(r['geometry']['afterGroupDrag'])
                # zoom
                s.measure_zoom(ds); s.page.wait_for_timeout(300); r['shots'].append(capture(s.page, version, 'D3-after-zoom', shots)); r['geometry']['afterZoom'] = geometry(s.page)
                # pan
                s.measure_pan(ds); s.page.wait_for_timeout(300); r['shots'].append(capture(s.page, version, 'D3-after-pan', shots)); r['geometry']['afterPan'] = geometry(s.page)
                # toolbar: click a visible card to show card toolbar
                vis = s.page.evaluate("""()=>{const vp=document.querySelector('.board-viewport').getBoundingClientRect(); for(const e of document.querySelectorAll('[data-im=\"card\"]')){const r=e.getBoundingClientRect(); if(r.width>0&&r.left>=vp.left+4&&r.right<=vp.right-4&&r.top>=vp.top+4&&r.bottom<=vp.bottom-4){const x=r.x+r.width/2,y=r.y+r.height/2; const hit=document.elementFromPoint(x,y); if(hit&&hit.closest('[data-im=\"card\"]')) return {id:e.getAttribute('data-card-id'),x,y,rect:{x:r.x,y:r.y,w:r.width,h:r.height}};}} return null;}""")
                if vis:
                    s.page.mouse.click(vis['x'], vis['y']); s.page.wait_for_timeout(700); r['toolbarClick'] = vis; r['shots'].append(capture(s.page, version, 'D3-toolbar', shots)); r['geometry']['toolbar'] = geometry(s.page)
                # back conversation
                s.back_to_conversation(); s.page.wait_for_timeout(400); r['shots'].append(capture(s.page, version, 'D3-conversation', shots)); r['geometry']['conversation'] = geometry(s.page)
                # settings
                s.enter_settings(); s.page.wait_for_timeout(400); r['shots'].append(capture(s.page, version, 'D3-settings', shots)); r['geometry']['settings'] = geometry(s.page)
            r['pageErrors'] = list(s.page_errors); r['valid'] = bool(not r['pageErrors'] and r['geometry']['initial']['counts']['cards'] == ds['expected']['cards'] and r['geometry']['initial']['counts']['groups'] == ds['expected']['groups'])
        except Exception as ex:
            r['errors'].append(traceback.format_exc()[-2500:]); log('VISUAL_ERROR', version=version, dataset=dname, error=str(ex)[:300])
        finally:
            try: s.stop()
            except Exception as ex: r['errors'].append('stop: ' + str(ex)[:200])
            r['finishedAt'] = F.now_iso(); out['datasets'][dname] = r; save()
    out['finishedAt'] = F.now_iso(); return out
lock = PerformanceLock(owner='Agent-B', task='windows-desktop-performance'); fake = None
try:
    log('acquiring_lock'); lock.acquire(timeout_s=7200); data['meta']['lock'] = {'acquiredAt': lock.acquired_at, 'token': lock.token}; log('lock_acquired', at=lock.acquired_at); save()
    fake = H.start_fake_provider(8734); versions = a.versions.split(','); datasets = a.datasets.split(',')
    for v in versions:
        r = run_version(v, datasets, fake, SHOTS); data['samples'].append(r); save()
    # pixel comparisons B vs T for matching screenshot names
    if Image is not None and np is not None and len(versions) >= 2:
        base = data['samples'][0]; other = data['samples'][1]
        for dname in datasets:
            b = base['datasets'].get(dname, {}); t = other['datasets'].get(dname, {})
            bm = {x['name']: x['path'] for x in b.get('shots', [])}; tm = {x['name']: x['path'] for x in t.get('shots', [])}
            for name in sorted(set(bm) & set(tm)):
                try:
                    ia = np.asarray(Image.open(bm[name]).convert('RGB')).astype(np.int16); ib = np.asarray(Image.open(tm[name]).convert('RGB')).astype(np.int16)
                    if ia.shape != ib.shape: data['comparisons'].append({'dataset': dname, 'name': name, 'shapeMismatch': True}); continue
                    diff = np.abs(ia - ib); data['comparisons'].append({'dataset': dname, 'name': name, 'meanAbsDiff': round(float(diff.mean()), 4), 'maxAbsDiff': int(diff.max()), 'fractionPixelsGt8': round(float((diff.max(axis=2) > 8).mean()), 6), 'bPath': bm[name], 'tPath': tm[name]})
                except Exception as ex: data['comparisons'].append({'dataset': dname, 'name': name, 'error': str(ex)[:200]})
    data['meta']['ok'] = True; save()
except Exception as ex:
    data['errors'].append(traceback.format_exc()[-4000:]); print('RUN_ERROR', data['errors'][-1], flush=True); save()
finally:
    try:
        if fake is not None: fake.shutdown(); fake.server_close()
    except Exception: pass
    try:
        lock.release(); data['meta']['lock']['releasedAt'] = F.now_iso(); log('lock_released')
    except Exception as ex: print('lock release err', ex)
    data['meta']['finishedAt'] = F.now_iso(); save()
print('VISUAL_DONE' if data['meta'].get('ok') else 'VISUAL_FAILED')