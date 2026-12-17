# -*- coding: utf-8 -*-
"""Agent F Phase 3B closeout zoom-threshold roundtrip specialization (60->40->60 x30, 25->12->25 x30, 100->view all->return local x30).

- Runs against real production dist + real backend + local fake provider in a single persistent page per version.
- All wheel/zoom transitions use real page.mouse.wheel at real measured blank board coordinates; no internal store calls.
- Legal low-detail viewports: 25% is a legal MIN_SCALE view; after entering 25%, 'view all' fits to a legal scale <= that and sets minScale, then wheel zooms down to 12% as a legal low-detail overview.
- Tracks full component mounts/unmounts from real DOM cards counts, lightweight paint counts from Canvas alpha sampling, image requests from real fetch/resource observer, bitmaps/object URLs from prototype counters, text cache stats by read-only prototype/observer counters where exposed, mount lifecycle, listeners, detached DOM via CDP DOM counters/heap snapshot support, save PUT count, card additions, reading position.
"""
from __future__ import annotations
import os, sys, json, time, argparse, traceback, shutil, statistics, math, re
from pathlib import Path
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path: sys.path.insert(0, str(HERE))
import phase3b_f_core as CORE, phase3b_f_fixtures as FX, phase3b_f_runtime as R, phase3b_f_browser as B, phase3b_f_formal as F
import phase3b_f_closeout as CL, phase3b_f_closeout_fixtures as FF
from playwright.sync_api import sync_playwright

THRESH_OBSERVER_JS = r"""(() => {
  if (window.__fTh) return;
  const L = window.__fTh = {fullMounts:0, fullUnmounts:0, fullActive:0, maxFull:0, litePaints:0, litePaintedLast:0, imageRequests:0, imageUrls:[], bitmapCreated:0, bitmapClosed:0, bitmapActive:0, objectUrlCreated:0, objectUrlRevoked:0, lastingElement:0, readingChanges:0, lastReading:null, errors:[], listenersAdded:0, listenersRemoved:0, observersCreated:0, observersDisconnected:0, textCacheOps:0, savePuts:0, savePutResponses:0, earlyPutBeforeAll:0, phase:'idle', lastView:null, viewChanges:0, timers:0};
  const isCard = (n) => n && n.nodeType === 1 && n.matches && n.matches('[data-im="card"][data-card-id]');
  const mo = new MutationObserver((rs) => { for (const r of rs) { for (const n of r.addedNodes) { if (isCard(n)) { L.fullMounts++; L.fullActive++; L.maxFull=Math.max(L.maxFull,L.fullActive); } } for (const n of r.removedNodes) { if (isCard(n)) { L.fullUnmounts++; L.fullActive=Math.max(0,L.fullActive-1); } } } });
  try { mo.observe(document.documentElement,{childList:true,subtree:true}); } catch(e) {}
  window.__fThInit = () => { if (window.__fThStarted) return; window.__fThStarted = true; document.querySelectorAll('[data-im="card"][data-card-id]').forEach(e=>{}); };
  // fetch observer: image requests to attachments + PUT /boards/*/state + early PUT detection
  const origFetch = window.fetch.bind(window);
  window.fetch = async function(input, opts) {
    const url = typeof input === 'string' ? input : (input && input.url) || String(input); let u; try{u=new URL(url,location.href);}catch(e){return origFetch(input,opts);}
    const method=String((opts&&opts.method)||(input&&input.method)||'GET').toUpperCase();
    if (u.pathname.startsWith('/api/attachments/') && u.pathname.endsWith('/content')) { L.imageRequests++; if(L.imageUrls.length<80) L.imageUrls.push(u.pathname); }
    if (u.pathname.includes('/api/interactive/boards/') && u.pathname.endsWith('/state') && method==='PUT') { L.savePuts++; if(L.litePaints>0 && L.phase!=='idle') L.earlyPutBeforeAll++; }
    const r = await origFetch(input, opts);
    if (r && r.ok && u.pathname.includes('/api/interactive/boards/') && u.pathname.endsWith('/state') && method==='PUT') L.savePutResponses++;
    return r;
  };
  // CanvasRenderingContext2D draw counting: count paints on board-lite-canvas
  for (const name of ['fillRect','fillText','strokeRect','fill','stroke','drawImage','strokeText']) { const orig=CanvasRenderingContext2D.prototype[name]; if(!orig) continue; const w=function(...a){ if(this.canvas && this.canvas.getAttribute && this.canvas.getAttribute('data-im')==='board-lite-canvas' && window.__fTh) { L.litePaints++; } return orig.apply(this,a); }; w.__fThWrap=true; CanvasRenderingContext2D.prototype[name]=w; }
  // ImageBitmap counters
  if (window.createImageBitmap) { const cb=window.createImageBitmap; window.createImageBitmap=async function(...a){ const b=await cb.apply(this,a); L.bitmapCreated++; L.bitmapActive++; try{ if(b&&b.close){const c=b.close.bind(b); b.close=function(){L.bitmapClosed++; L.bitmapActive=Math.max(0,L.bitmapActive-1); return c();};} }catch(e){} return b; }; }
  // URL object counters
  const cu=URL.createObjectURL, ru=URL.revokeObjectURL; URL.createObjectURL=function(o){L.objectUrlCreated++; return cu.call(URL,o);}; URL.revokeObjectURL=function(u){L.objectUrlRevoked++; return ru.call(URL,u);};
  // listeners/observers counters
  const add=EventTarget.prototype.addEventListener, rem=EventTarget.prototype.removeEventListener; EventTarget.prototype.addEventListener=function(t,f,o){L.listenersAdded++; return add.call(this,t,f,o);}; EventTarget.prototype.removeEventListener=function(t,f,o){L.listenersRemoved++; return rem.call(this,t,f,o);};
  for (const name of ['MutationObserver','ResizeObserver','IntersectionObserver']) { const O=window[name]; if(!O) continue; const W=function(cb){const o=new O(cb); L.observersCreated++; const d=o.disconnect.bind(o); o.disconnect=function(){L.observersDisconnected++; return d();}; return o;}; W.prototype=O.prototype; window[name]=W; }
  // snapshot of counters
  L.snap = () => ({fullMounts:L.fullMounts,fullUnmounts:L.fullUnmounts,fullActive:L.fullActive,maxFull:L.maxFull,litePaints:L.litePaints,imageRequests:L.imageRequests,imageUrls:L.imageUrls.slice(),bitmapCreated:L.bitmapCreated,bitmapClosed:L.bitmapClosed,bitmapActive:L.bitmapActive,objectUrlCreated:L.objectUrlCreated,objectUrlRevoked:L.objectUrlRevoked,listenersAdded:L.listenersAdded,listenersRemoved:L.listenersRemoved,observersCreated:L.observersCreated,observersDisconnected:L.observersDisconnected,savePuts:L.savePuts,savePutResponses:L.savePutResponses,earlyPutBeforeAll:L.earlyPutBeforeAll,viewChanges:L.viewChanges,readingChanges:L.readingChanges,lastReading:L.lastReading});
})();"""

def page_state(page):
    return page.evaluate("""()=>{const s=document.querySelector('.board-surface'); const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); const cards=[...document.querySelectorAll('[data-im=\"card\"][data-card-id]')]; const svgLinks=[...document.querySelectorAll('g[data-link-id]')].map(e=>e.getAttribute('data-link-id')); const gs=[...document.querySelectorAll('[data-im=\"group\"][data-group-id]')].map(e=>e.getAttribute('data-group-id')); return {transform:s?getComputedStyle(s).transform:null, cards:cards.length, cardIds:cards.map(e=>e.getAttribute('data-card-id')), liteCanvas:!!c, liteDatasetCount:c?Number(c.dataset.liCardCount||0):0, links:svgLinks, groups:gs, dialogs:[...document.querySelectorAll('[role=dialog]')].map(d=>d.getAttribute('aria-label')||String(d.className).slice(0,40)), saveLabel:(document.querySelector('[data-iw-chrome-save]')||{}).getAttribute?document.querySelector('[data-iw-chrome-save]').getAttribute('aria-label'):null, bodyText:document.body.innerText.slice(0,120)};}""")
def reading_pos(page, card_id='f00001'):
    """Real scroll/position state of the long card; not a production state write."""
    return page.evaluate("""(id)=>{const c=document.querySelector('[data-im=\"card\"][data-card-id=\"'+id+'\"]'); if(!c)return {present:false}; const b=c.querySelector('[data-im=\"card-body\"]'); const r=c.getBoundingClientRect(); return {present:true,scrollTop:b?b.scrollTop:0,scrollHeight:b?b.scrollHeight:0,clientHeight:b?b.clientHeight:0,rect:{x:r.x,y:r.y,w:r.width,h:r.height},transform:(document.querySelector('.board-surface')?getComputedStyle(document.querySelector('.board-surface')).transform:null)};}""", card_id)
def sample_lite_painted(bp, ds):
    """Count lightweight painted cards by Canvas alpha sampling (independent), and image requests etc."""
    snap = bp.snapshot()
    if not snap.get('ok'): return {'ok': False, 'paintedCount': 0}
    if not snap.get('lite'): return {'ok': True, 'paintedCount': 0, 'canvasAbsent': True}
    tr = CORE.parse_transform(snap['transform'])
    le = bp.canvas_card_sample(ds['cards'], tr, snap['viewport'])
    px = bp.canvas_sample()
    return {'ok': True, 'paintedCount': len(le.get('paintedIds', [])), 'paintedIdsSample': le.get('paintedIds', [])[:12], 'nonzeroPixels': px.get('nonzeroPixels'), 'liteDatasetCount': (snap.get('lite') or [{}])[0].get('ds', {}).get('liCardCount'), 'transform': snap['transform']}

def send_wheels(page, x, y, deltas, spacing=30):
    """Real mouse wheel input at blank point. Returns total wall and final state; no internal store access."""
    page.mouse.move(x, y); page.wait_for_timeout(60); t0 = time.perf_counter()
    for d in deltas:
        page.mouse.wheel(0, d); page.wait_for_timeout(spacing)
    page.wait_for_timeout(180); return round((time.perf_counter() - t0) * 1000, 3)
def find_blank_point(page, wv=None):
    """Find blank point by real elementFromPoint hit-test (uses current viewport & occluders); robust in low zoom."""
    return CL.scan_blank_point(page)
def wheel_to_scale(page, target, max_iter=24, tolerance=0.006, spacing=18):
    """Use real wheel events at blank coordinate to converge actual .board-surface scale to target; returns path record."""
    wv = CL.board_view(page); cur = float(wv['scale']); logs = []; ok = False
    for it in range(max_iter):
        if abs(cur - target) <= tolerance: ok = True; break
        ratio = target / cur; factor = math.exp(-(-120) * 0.0015)  # wheel up increases scale by exp(0.18)=1.1972
        step = 120 if ratio > 1 else -120
        pt = find_blank_point(page); x, y = pt.get('x'), pt.get('y')
        if x is None: raise RuntimeError('no blank point while wheel_to_scale: %r' % pt)
        page.mouse.move(x, y); page.mouse.wheel(0, step); page.wait_for_timeout(spacing); cur = CL.board_view(page)['scale']; logs.append({'target': target, 'wheel': step, 'scale': round(cur, 6)})
        if cur <= 0.01 or cur >= 2.51: break
    ok = abs(cur - target) <= max(tolerance, 0.06 * target)
    return {'ok': ok, 'target': target, 'finalScale': cur, 'steps': logs}

def run_roundtrip(pw, dist, static, be, bid, ver, out, stack_name, ds, start_scale, high_scale, low_scale, high_min_scale, cycles=30, fps_observer=False):
    """One zoom threshold group run in a single persistent page: full<->lite layer handoff 30 cycles."""
    bp = None; rec = {'version': ver, 'group': stack_name, 'dataset': 'grid-closeout-threshold', 'cyclesRequested': cycles, 'startScale': start_scale, 'highScale': high_scale, 'lowScale': low_scale, 'cycles': [], 'valid': False, 'startedAt': CL.now_iso()}
    try:
        be.reset_board(ds, bid, {'x': 0, 'y': 0, 'scale': start_scale})
        bp = CL.closeout_page(pw, dist, static.url, be.token, be.port, view={'x': 0, 'y': 0, 'scale': start_scale}, board_id=bid, extra_init=[THRESH_OBSERVER_JS])
        B.wait_board(bp.page, 30000); B.wait_until(lambda: F.topic_state_id(bp) == bid, timeout=12000); bp.page.wait_for_timeout(700)
        page = bp.page; st_before = be.req('/api/interactive/boards/%s/state' % bid); before_seq = st_before.get('seq'); before_ids = [c['id'] for c in st_before.get('state', {}).get('cards', [])]; before_links = [l['id'] for l in st_before.get('state', {}).get('links', [])]; before_groups = [g['id'] for g in st_before.get('state', {}).get('groups', [])]
        rec['preScale'] = CL.board_view(page)['scale']
        # set up at high legal scale with real wheel at blank point (from cache start)
        wh = wheel_to_scale(page, high_scale); rec['setupWheelToHigh'] = wh; page.wait_for_timeout(200)
        # wait for stable render; record explicit origin reading position using visible DOM lite canvas / card rects
        stable = False; last = None
        for _ in range(60):
            st = page_state(page); key = (st['transform'], st['cards'], st['liteDatasetCount'])
            if key == last: stable = True; break
            last = key; page.wait_for_timeout(100)
        rec['setupStable'] = stable; rec['originState'] = page_state(page); rec['originLitePainted'] = sample_lite_painted(bp, ds)
        if not wh['ok']: rec['setupError'] = 'wheel_to_scale high failed'
        cycle_recs = []
        for k in range(cycles):
            c = {'cycle': k + 1, 'startedAt': CL.now_iso()}
            # high -> low via real wheel at blank point; measure event timeline and max frame gap
            pt = find_blank_point(page)
            if not pt.get('ok'): raise RuntimeError('no blank point at high phase: %r' % pt)
            CL.frames_begin(page); m0 = CL.perf_metrics_delta(page)
            # compute wheel deltas to go high->low using exponential factor; log each scale from surface after batch
            ratio = low_scale / high_scale; n = max(1, round(math.log(ratio) / math.log(math.exp(-0.18))))
            deltas_down = [120] * n
            wall_down = send_wheels(page, pt['x'], pt['y'], deltas_down, spacing=24)
            fr_down = CL.frames_collect(page); fr_down.pop('timeline', None); fr_down.pop('intervals', None); m1 = CL.perf_metrics_delta(page)
            s_low = CL.board_view(page)['scale']; c['down'] = {'wheelSteps': deltas_down, 'driverWallMs': wall_down, 'scaleAfter': s_low, 'frames': fr_down, 'perfDelta': CL.diff_metrics(m0, m1), 'blankPoint': pt}
            page.wait_for_timeout(220)
            c['lowState'] = page_state(page); c['litePaintedAtLow'] = sample_lite_painted(bp, ds); c['thAfterLow'] = page.evaluate('()=>window.__fTh.snap()'); c['readingAtLow'] = reading_pos(page, ds.get('meta', {}).get('longCardId', 'f00001'))
            # low -> high
            pt2 = find_blank_point(page)
            if not pt2.get('ok'): raise RuntimeError('no blank point at low phase: %r' % pt2)
            CL.frames_begin(page); n0 = CL.perf_metrics_delta(page)
            ratio_up = high_scale / max(s_low, 1e-6); n_up = max(1, round(math.log(ratio_up) / math.log(math.exp(0.18))))
            deltas_up = [-120] * n_up
            wall_up = send_wheels(page, pt2['x'], pt2['y'], deltas_up, spacing=24)
            fr_up = CL.frames_collect(page); fr_up.pop('timeline', None); fr_up.pop('intervals', None); n1 = CL.perf_metrics_delta(page)
            s_back = CL.board_view(page)['scale']; c['up'] = {'wheelSteps': deltas_up, 'driverWallMs': wall_up, 'scaleAfter': s_back, 'frames': fr_up, 'perfDelta': CL.diff_metrics(n0, n1), 'blankPoint': pt2}
            page.wait_for_timeout(220)
            c['highState'] = page_state(page); c['thAfterHigh'] = page.evaluate('()=>window.__fTh.snap()'); c['readingAtHigh'] = reading_pos(page, ds.get('meta', {}).get('longCardId', 'f00001'))
            c['scaleCloseToHigh'] = abs(s_back - high_scale) <= 0.04 * high_scale; c['scaleCloseToLow'] = abs(s_low - low_scale) <= 0.05 * low_scale
            c['validTransition'] = bool(abs(s_low - high_scale) > 0.01 and s_low < high_scale and s_back > s_low + 0.01)
            cycle_recs.append(c); rec['cycles'] = cycle_recs
            if k % 5 == 0: print('TH', stack_name, ver, 'cycle', k + 1, 'high', round(high_scale, 3), 'low', round(s_low, 3), 'back', round(s_back, 3), 'downMs', wall_down, 'upMs', wall_up, flush=True)
        # final observation + screenshot + GC heap
        rec['finalState'] = page_state(page); rec['finalLitePainted'] = sample_lite_painted(bp, ds); rec['thFinal'] = page.evaluate('()=>window.__fTh.snap()'); rec['pageErrors'] = list(bp.page_errors); rec['externalRequests'] = list(bp.external); rec['consoleErrors'] = list(bp.console[-10:])
        try:
            rec['heapAfterGC'] = (bp.cdp.send('HeapProfiler.collectGarbage'), bp.cdp.send('HeapProfiler.collectGarbage'), bp.heap())[-1]; rec['domCounters'] = bp.dom(); rec['metrics'] = bp.metrics()
        except Exception as ex: rec['heapError'] = str(ex)[:160]
        rec['screenshot'] = bp.screenshot(out / ('threshold-%s-%s-end.png' % (ver, stack_name)))
        after_state = be.req('/api/interactive/boards/%s/state' % bid); after = after_state.get('state', {})
        after_ids = [c['id'] for c in after.get('cards', [])]; after_links = [l['id'] for l in after.get('links', [])]; after_groups = [g['id'] for g in after.get('groups', [])]
        def sig(state): return sorted((c['id'], float(c['x']), float(c['y']), c.get('folded'), c.get('bookmarked'), c.get('hidden')) for c in state.get('cards', []))
        rec['backendCheck'] = {'beforeSeq': before_seq, 'afterSeq': after_state.get('seq'), 'cardsBefore': len(before_ids), 'cardsAfter': len(after_ids), 'sameCardIdSet': sorted(before_ids) == sorted(after_ids), 'sameLinks': sorted(before_links) == sorted(after_links), 'sameGroups': sorted(before_groups) == sorted(after_groups), 'formalBoardUnchanged': sig(st_before.get('state', {})) == sig(after), 'extraSavePutsServerSeqDelta': int(after_state.get('seq') or 0) - int(before_seq or 0)}
        # is expected view state after restore near origin? check reading/zoom position
        rec['restoredHighScale'] = rec['cycles'][-1]['up']['scaleAfter'] if rec['cycles'] else None
        th = rec.get('thFinal') or {}; rec['valid'] = bool(len(cycle_recs) == cycles and all(x['validTransition'] for x in cycle_recs) and not rec['pageErrors'] and not rec['externalRequests'] and rec['backendCheck']['sameCardIdSet'] and rec['backendCheck']['sameLinks'] and rec['backendCheck']['sameGroups'] and rec['backendCheck']['formalBoardUnchanged'])
        rec['invalidReasons'] = [k for k, ok in [('cycles', len(cycle_recs) == cycles and all(x['validTransition'] for x in cycle_recs)), ('pageErrors', not rec['pageErrors']), ('external', not rec['externalRequests']), ('backendStable', rec['backendCheck']['sameCardIdSet'] and rec['backendCheck']['sameLinks'] and rec['backendCheck']['sameGroups'] and rec['backendCheck']['formalBoardUnchanged'])] if not ok]
    except Exception as ex:
        rec['valid'] = False; rec['error'] = str(ex)[:500]; rec['trace'] = traceback.format_exc()[-1600:]
    finally:
        try:
            if bp: bp.close()
        except Exception: pass
        rec['finishedAt'] = CL.now_iso()
    return rec
