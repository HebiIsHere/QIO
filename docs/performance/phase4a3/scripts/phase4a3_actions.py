# -*- coding: utf-8 -*-
"""QIO Phase 4A3 Lead formal measurement runner. TEST TOOLING ONLY (no production edits).

One process per formal round; one uvicorn backend; one Playwright Chromium; one page. High-resource work is strictly serial.
Formal scale: S0 x2, S1 x3, S2 x3, S3 x2, S4 x1 group (3 in-app enter/exit cycles on S2 data).
"""
from __future__ import annotations
import argparse, json, os, shutil, statistics, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a3_harness as h
import phase4a3_layouts as L
from playwright.sync_api import sync_playwright

# Verified frozen production dist (reused; not rebuilt by this script) and fixed A1 backend source.
# These machine paths are defaults only; can be overridden by environment or CLI.
A1_SHA = "5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f"
A1_DIST_DEFAULT = r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4"
A1_SRC_DEFAULT = r"D:\qio-dev\worktrees\qio-p4a3-lead\backend\src"
RUN_DEFAULT = r"D:\qio-dev\_work\qio-phase4a3-run"
RESULT_DEFAULT = str(HERE.parent / "data")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
VIEWPORT = (1656, 1026); DPR = 1

VIEW_SEED_JS = """(() => { try { const og=Storage.prototype.getItem; Storage.prototype.getItem=function(k){ if(typeof k==='string'&&k.startsWith('qio-board-view:')) return JSON.stringify({x:0,y:0,scale:1}); return og.call(this,k); }; } catch(e){} })();"""


def read_state_view(page):
    return page.evaluate("""() => { const vp=document.querySelector('.board-viewport'), sf=document.querySelector('.board-surface'); if(!vp||!sf) return null; const r=vp.getBoundingClientRect(); const tr=getComputedStyle(sf).transform; let tx=0,ty=0,scale=1; if(tr&&tr!=='none'){const m=tr.match(/matrix[(]([^)]+)[)]/); if(m){const a=m[1].split(',').map(Number);tx=a[4];ty=a[5];scale=a[0];}} return {left:r.left,top:r.top,width:r.width,height:r.height,tx,ty,scale}; }""")


def view_dom_info(page, card_ids=None):
    return page.evaluate("""(ids) => {
      const vp=document.querySelector('.board-viewport'); if(!vp) return null; const r=vp.getBoundingClientRect();
      const stg=document.querySelector('[data-im="interactive-stage"]'); const sf=document.querySelector('.board-surface');
      const area=(a,b)=>Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))*Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
      let tx=0,ty=0,scale=1; if(sf){const tr=getComputedStyle(sf).transform; if(tr&&tr!=='none'){const m=tr.match(/matrix[(]([^)]+)[)]/); if(m){const a=m[1].split(',').map(Number); tx=a[4];ty=a[5];scale=a[0];}}}
      const cards=[...document.querySelectorAll('article[data-im="card"]')].map(e=>{const b=e.getBoundingClientRect(); const im=e.querySelector('img[data-im="card-cover-img"]'); const cv=e.querySelector('canvas[data-im="card-cover-img"]'); const rr=(b.width>0&&b.height>0); return {id:e.getAttribute('data-card-id'), kind:e.getAttribute('data-kind')||'', cls:e.className, state:e.getAttribute('data-card-state')||'', cover:!!im, hasCanvasCover:!!cv, x:+b.x.toFixed(2),y:+b.y.toFixed(2),w:+b.width.toFixed(2),h:+b.height.toFixed(2), visible:rr && (Math.min(b.right,r.right)-Math.max(b.left,r.left)>0) && (Math.min(b.bottom,r.bottom)-Math.max(b.top,r.top)>0), complete: im?!!im.complete:false, nw:im?im.naturalWidth:0, nh:im?im.naturalHeight:0, src: im && im.currentSrc ? im.currentSrc.slice(0,60): (im&&im.src?im.src.slice(0,60):'') };});
      const stgc=stg?.querySelector('canvas[data-im="board-lite-canvas"]');
      return {vp:{left:r.left,top:r.top,width:r.width,height:r.height},tx,ty,scale,board:stg?stg.getAttribute('data-board-id'):null,topic:stg?stg.getAttribute('data-topic-id'):null,inert:stg?Boolean(stg.inert||stg.hasAttribute('inert')):null,phase:stg?stg.getAttribute('data-switch-phase'):null,cards,totalCards:document.querySelectorAll('article[data-im="card"]').length, imgCount:document.querySelectorAll('img[data-im="card-cover-img"]').length, liteCanvas: stgc?{present:true, width:stgc.width,height:stgc.height,liCardCount:Number(stgc.dataset.liCardCount||0),rect:stgc.getBoundingClientRect().toJSON()}:{present:false}};
    }""", card_ids or [])


def wait_ready(page, card_ids, timeout_ms=30000):
    """Wait until every target card id is mounted in DOM, its image is complete && naturalWidth>0 && naturalHeight>0, its rect visible in viewport, and this state persists through two animation frames."""
    return page.evaluate("""({ids, timeoutMs}) => new Promise(resolve => {
      const t0=performance.now(), deadline=t0+timeoutMs; const first={}; let pending=new Set(ids), checks=0; let latest={};
      const vp=()=>document.querySelector('.board-viewport');
      function info(id){ const e=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(id)+'"]'); if(!e) return {mounted:false, ok:false}; const r=e.getBoundingClientRect(); const v=vp().getBoundingClientRect(); const im=e.querySelector('img[data-im="card-cover-img"]'); const iv= im? Math.max(0,Math.min(r.right,v.right)-Math.max(r.left,v.left))*Math.max(0,Math.min(r.bottom,v.bottom)-Math.max(r.top,v.top)) : 0; const rectArea=Math.max(0,r.width)*Math.max(0,r.height); const cs=im?getComputedStyle(im):null; const vis=!!im&&!!cs&&cs.display!=='none'&&cs.visibility!=='hidden'&&Number(cs.opacity)>0&&im.getBoundingClientRect().width>0&&im.getBoundingClientRect().height>0; const ok=!!im && im.complete===true && im.naturalWidth>0 && im.naturalHeight>0 && vis && iv>0; return {mounted:true, ok, complete:im?im.complete:false, nw:im?im.naturalWidth:0, nh:im?im.naturalHeight:0, iv, rectArea, srcKind: im? (String(im.currentSrc||im.src||'').startsWith('blob:')?'blob':String(im.currentSrc||im.src||'').startsWith('data:')?'data':'http'):null, rect:{x:r.x,y:r.y,w:r.width,h:r.height}}; }
      function tick(){ const now=performance.now(); checks++; for(const id of Array.from(pending)){ const f=info(id); latest[id]=f; if(f.ok){ if(first[id]===undefined) first[id]=now; if(now-first[id]>=15) pending.delete(id); } else if(first[id]!==undefined) delete first[id]; }
        if(!pending.size) return resolve({ok:true, started:t0, allComplete:performance.now(), firstByCard:first, firstValid:Math.min(...Object.values(first)), checks, latest});
        if(performance.now()>=deadline) return resolve({ok:false, started:t0, pending:Array.from(pending), firstByCard:first, latest, checks, elapsedMs:performance.now()-t0});
        requestAnimationFrame(tick); }
      requestAnimationFrame(tick);
    })""", {"ids": card_ids, "timeoutMs": timeout_ms})


def ids_fully_visible(page):
    return page.evaluate("""() => { const v=document.querySelector('.board-viewport')?.getBoundingClientRect(); if(!v) return []; return [...document.querySelectorAll('article[data-im="card"][data-card-id]')].filter(e=>{const r=e.getBoundingClientRect(); return r.width>0&&r.height>0&&Math.min(r.bottom,v.bottom)-Math.max(r.top,v.top)>0&&Math.min(r.right,v.right)-Math.max(r.left,v.left)>0;}).map(e=>e.getAttribute('data-card-id')); }""")


def img_resource_stats(page):
    return page.evaluate("""() => ({imgs: [...document.querySelectorAll('img[data-im="card-cover-img"]')].map(i=>({complete:i.complete,nw:i.naturalWidth,nh:i.naturalHeight,srcKind:String(i.currentSrc||i.src||'').startsWith('blob:')?'blob':'other'})), domCards: document.querySelectorAll('article[data-im="card"][data-card-id]').length, canvases: document.querySelectorAll('canvas').length})""")


def find_blank_point(page, fx, fy):
    return page.evaluate("""([fx,fy]) => { const vp=document.querySelector('.board-viewport'); if(!vp) return null; const r=vp.getBoundingClientRect(); const xs=[0.97,0.93,0.88,0.83,0.78,0.72,0.66,0.6,0.54,0.48,0.42,0.36,0.30,0.24,0.18,0.12,0.06]; const ys=[fy, fy-0.04, fy+0.04, fy-0.08, fy+0.08, fy-0.12, fy+0.12, 0.5, 0.45, 0.55, 0.6, 0.4]; for(const yf of ys) for(const xf of xs){ const x=Math.round(r.left+r.width*xf), y=Math.round(r.top+r.height*yf); const e=document.elementFromPoint(x,y); if(e&&!e.closest('article[data-im="card"]')&&!e.closest('button')&&!e.closest('input')&&!e.closest('[contenteditable]')&&e.closest('.board-viewport')) return {x,y,tag:e.tagName,cls:(e.className||'').toString().slice(0,60)}; } return null; }""", [fx, fy])


def blank_pan(page, dx, dy, steps=10, hold_ms=15, duration_ms=400.0):
    """Real pointer drag on blank viewport. Returns start/end point, actual wall duration (monotonic before down .. after up)."""
    pt = find_blank_point(page, 0.5, 0.93)
    if not pt: raise RuntimeError('no blank pan point')
    # ensure the endpoint stays inside viewport; caller responsible for dx/dy magnitude
    x0 = pt['x']; y0 = pt['y']
    t0 = time.perf_counter()
    page.mouse.move(x0, y0); page.wait_for_timeout(20)
    page.mouse.down()
    try:
        for i in range(1, steps + 1):
            page.mouse.move(x0 + dx * i / steps, y0 + dy * i / steps)
            if hold_ms: c = time.perf_counter(); target = t0 + duration_ms * i / steps; rem = target - c
            page.wait_for_timeout(max(1, int(hold_ms)))
    finally:
        page.mouse.up()
    t1 = time.perf_counter()
    return {'from': [x0, y0], 'dx': dx, 'dy': dy, 'steps': steps, 'wallMs': round((t1 - t0) * 1000, 2)}


def drive_gesture(page, kind, duration_ms, tick_ms=16, dx=60, dy=40, path_radius=24, mouse=(300, 300), guard=None):
    """Real input events only. Drive a continuous gesture for a target duration (page side real input via Playwright mouse.*).

    kind in ('pan','zoom','idle').
    For 'pan': pointer down at blank point, repeated small moves forming a bounded path around start, pointer up.
    For 'zoom': wheel at fixed point, deltaY alternates small chunks so scale oscillates around start scale.
    Actual event times: returns startMs/endMs in time.perf_counter; caller correlates with probe markers.
    """
    t0 = time.perf_counter()
    guard = guard or getattr(page, '_guard', None)
    n = 0
    down = False
    try:
      while (time.perf_counter() - t0) * 1000 < duration_ms:
        u = (time.perf_counter() - t0) / (duration_ms / 1000.0)
        if kind == 'pan':
            # oscillating blank pan path (net displacement bounded; pointer stays inside viewport)
            a = u * 2 * 3.141592653589793 * 1.5
            x = mouse[0] + path_radius * (1 - (1 - min(1.0, u * 4) if u < 0.25 else 1)) * 0
            # simple small circle around point: radius 24 CSS px
            x = mouse[0] + path_radius * __import__('math').sin(a)
            y = mouse[1] + path_radius * __import__('math').cos(a)
            if n == 0:
                page.mouse.move(mouse[0], mouse[1]); page.wait_for_timeout(15)
                if guard is not None: guard.check_during_round()
                page.mouse.down(); down = True
            page.mouse.move(x, y)
        elif kind == 'zoom':
            # oscillating wheel chunks around mouse anchor; magnitude bounded so scale stays valid
            sign = 1 if (n % 40) < 20 else -1
            page.mouse.wheel(0, sign * 12)
        else:
            page.wait_for_timeout(tick_ms)
        n += 1
        # pace using real wall clock; mouse.move/wheel are immediate; sleep small
        elapsed = (time.perf_counter() - t0) * 1000
        sleep_ms = min(tick_ms, max(1.0, duration_ms - elapsed))
        if sleep_ms > 0.5: page.wait_for_timeout(sleep_ms)
        if guard is not None: guard.check_during_round()
    finally:
      if down:
        try: page.mouse.up()
        except Exception: pass
    t1 = time.perf_counter()
    return {'kind': kind, 'events': n, 'requestedMs': duration_ms, 'wallMs': round((t1 - t0) * 1000, 2)}


def drag_card_by_id(page, card_id, duration_ms=3000, amplitude=10, period_ms=700, y_frac=0.24, guard=None):
    """Real pointer drag of one card in a bounded small oscillating path. Returns actual duration and card rects before/after."""
    box = page.evaluate("""(cid) => { const el=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(cid)+'"]'); if(!el) return null; const r=el.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; }""", card_id)
    if not box: raise RuntimeError('card not mounted: ' + card_id)
    x = box['x'] + box['w'] * 0.5; y = box['y'] + min(box['h'] * y_frac, 44.0)
    guard = guard or getattr(page, '_guard', None)
    page.mouse.move(x, y); page.wait_for_timeout(25)
    if guard is not None:
        try: guard.check_during_round()
        except Exception: return {'cardId': card_id, 'cancelledBeforeDown': True}
    t0 = time.perf_counter(); page.mouse.down(); n = 0
    try:
        while (time.perf_counter() - t0) * 1000 < duration_ms - 80:
            el = (time.perf_counter() - t0) * 1000
            ph = el / period_ms * 2 * 3.141592653589793
            px = x + amplitude * __import__('math').sin(ph); py = y + amplitude * 0.4 * __import__('math').cos(ph) - amplitude * 0.4
            page.mouse.move(px, py); n += 1; page.wait_for_timeout(16)
            if guard is not None: guard.check_during_round()
        # return near start so card net displacement is small (but some move proves drag happened)
        page.wait_for_timeout(40)
    finally:
        page.mouse.up()
    t1 = time.perf_counter()
    page.wait_for_timeout(250)
    after = page.evaluate("""(cid) => { const el=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(cid)+'"]'); if(!el) return null; const r=el.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; }""", card_id)
    return {'cardId': card_id, 'before': box, 'after': after, 'dxPx': (after['x'] - box['x']) if after else None, 'dyPx': (after['y'] - box['y']) if after else None, 'events': n, 'wallMs': round((t1 - t0) * 1000, 2)}


def zoom_to_scale(page, target, anchor=(1540, 548), max_steps=45):
    """Real wheel events at anchor to reach target scale (from CSS matrix). Returns observed steps and final view."""
    import math
    steps = 0; last_scale = None
    for k in range(max_steps):
        sv = read_state_view(page)
        cur = sv['scale'] if sv else 1.0
        last_scale = cur
        if abs(cur - target) / target <= (0.03 if target < 0.5 else 0.006): break
        delta = -math.log(target / cur) / 0.0015
        chunk = max(-300.0, min(300.0, delta))
        if abs(chunk) < 1.0: break
        page.mouse.wheel(0, chunk); page.wait_for_timeout(45); steps += 1
    page.wait_for_timeout(120)
    sv = read_state_view(page)
    return {'target': target, 'scale': sv['scale'] if sv else None, 'steps': steps}


def lite_snapshot(page):
    return page.evaluate("""() => { const c=document.querySelector('canvas[data-im="board-lite-canvas"]'); if(!c) return {present:false}; const r=c.getBoundingClientRect(); return {present:true, width:c.width,height:c.height, cssWidth:r.width,cssHeight:r.height, liCardCount:Number(c.dataset.liCardCount||0), visible:String(c.dataset.liVisibleCount||''), domCards:document.querySelectorAll('article[data-im="card"][data-card-id]').length, domImgCovers:document.querySelectorAll('img[data-im="card-cover-img"]').length}; }""")