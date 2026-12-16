# -*- coding: utf-8 -*-
"""Agent-B formal Windows Tauri Release desktop measurement harness."""
import os, sys, json, time, shutil, subprocess, threading, urllib.request, urllib.error, datetime, statistics, traceback, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
import qio_datasets as DS
from playwright.sync_api import sync_playwright
import psutil

AGENT_B = H.AGENT_B; RAW = H.RAW; DESKTOP = H.DESKTOP; PERF = H.PERF; SHOTS = H.SHOTS
NATIVE = {'B': DESKTOP / 'native-B' / 'qio-B.exe', 'T': DESKTOP / 'native-T' / 'qio-T.exe', 'S': DESKTOP / 'native-S' / 'qio-S.exe'}

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')

JS_INSTALL = r'''
(() => {
  if (window.__qioAgentB) return;
  window.__qioAgentB = true;
  window.__frames = {active:false, timeline:[]};
  window.__startFrames = async () => { await new Promise(r=>requestAnimationFrame(r)); window.__frames.timeline=[performance.now()]; window.__frames.active=true; const cb=()=>{ if(window.__frames.active){ window.__frames.timeline.push(performance.now()); requestAnimationFrame(cb);} }; requestAnimationFrame(cb); };
  window.__endFrames = async () => { await new Promise(r=>requestAnimationFrame(r)); await new Promise(r=>requestAnimationFrame(r)); window.__frames.active=false; return window.__frames.timeline; };
  window.__longTasks = [];
  try { new PerformanceObserver(list => { for (const e of list.getEntries()) window.__longTasks.push({start:e.startTime, duration:e.duration}); }).observe({type:'longtask', buffered:false}); } catch(e) {}
  window.__resetLongTasks = () => { window.__longTasks = []; };
  window.__saves = {issued:0, completed:0, pending:0, lastIssuedAt:0, lastCompletedAt:0, events:[]};
  if (!window.__savesInstalled) {
    window.__savesInstalled = true;
    const orig = window.fetch;
    window.fetch = async function(input, opts) {
      const url = typeof input === 'string' ? input : (input && input.url) || String(input);
      const method = (opts && opts.method) || 'GET';
      if (url.includes('/api/interactive/boards/') && url.endsWith('/state') && method === 'PUT') {
        const s = window.__saves; s.issued++; s.pending++; s.lastIssuedAt = performance.now(); s.events.push({kind:'issued', t:s.lastIssuedAt});
        try { const res = await orig.apply(this, arguments); s.completed++; s.pending--; s.lastCompletedAt = performance.now(); s.events.push({kind:'completed', t:s.lastCompletedAt, status:res.status}); return res; }
        catch(e) { s.pending--; s.events.push({kind:'error', t:performance.now(), err:String(e)}); throw e; }
      }
      return orig.apply(this, arguments);
    };
  }
  window.__resetSaves = () => { window.__saves = {issued:0, completed:0, pending:0, lastIssuedAt:0, lastCompletedAt:0, events:[]}; };
})();
'''

JS_MOUNT_WATCH = r'''
(() => {
  const expected = window.__expectedCounts || {cards:0, groups:0, links:0};
  const w = window.__mountWatch = {start: performance.now(), clickAt:null, boardAt:null, stableAt:null, done:false, error:null, frames:0, counts:{cards:0,groups:0,links:0}, toolbarVisible:false, stableFrames:0};
  const clickHandler = (e) => { if (e.target && e.target.closest && e.target.closest('[data-target-mode="interactive"]')) { w.clickAt = performance.now(); } };
  document.addEventListener('click', clickHandler, true);
  const loop = () => {
    if (w.done) return;
    const now = performance.now();
    if (now - w.start > 60000) { w.error = 'mount timeout'; w.done = true; return; }
    const board = document.querySelector('[data-im="board"]');
    const br = board && board.getBoundingClientRect();
    if (!w.boardAt && board && br && br.width > 0 && br.height > 0) w.boardAt = now;
    if (w.boardAt) {
      const cards = document.querySelectorAll('[data-im="card"]').length;
      const groups = document.querySelectorAll('[data-im="group"]').length;
      const links = document.querySelectorAll('g[data-link-id]').length;
      const tb = document.querySelector('[data-im="board-toolbar"]');
      const tr = tb && tb.getBoundingClientRect();
      w.counts = {cards, groups, links}; w.toolbarVisible = !!(tb && tr && tr.width > 0 && tr.height > 0);
      const ok = cards === expected.cards && groups === expected.groups && (expected.links === 0 || links >= expected.links) && w.toolbarVisible;
      if (ok) { w.frames++; if (w.frames >= 3) { w.stableAt = now; w.stableFrames = w.frames; w.done = true; return; } } else { w.frames = 0; }
    }
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
})();
'''

JS_INSTALL_ACTION = r'''
(args) => {
  const kind = args.kind; const targetId = args.targetId;
  const surface = document.querySelector('.board-surface');
  const vp = document.querySelector('.board-viewport');
  const target = kind === 'dragCard' ? document.querySelector('[data-im="card"][data-card-id="' + targetId + '"]') : kind === 'dragGroup' ? document.querySelector('[data-im="group"][data-group-id="' + targetId + '"]') : surface;
  if (!target) return {ok:false, error:'target missing'};
  const w = window.__actionWatch = {kind, targetId, tDown:null, tUp:null, tChange:null, active:true, moves:0, initial:null};
  w.initial = kind === 'pan' ? getComputedStyle(surface).transform : (()=>{const r=target.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};})();
  const downHandler = (e) => { if (w.tDown !== null) return; if (kind === 'dragCard') { if (!e.target.closest || !e.target.closest('[data-im="card"][data-card-id="' + targetId + '"]')) return; } else if (kind === 'dragGroup') { if (!e.target.closest || !e.target.closest('[data-im="group-head"]')) return; } else { if (!e.target.closest || !e.target.closest('.board-viewport')) return; } w.tDown = performance.now(); };
  const upHandler = (e) => { if (w.tDown !== null && w.tUp === null) w.tUp = performance.now(); };
  const moveHandler = (e) => { if (w.tDown !== null) w.moves++; };
  document.addEventListener('pointerdown', downHandler, true); document.addEventListener('pointerup', upHandler, true); document.addEventListener('pointermove', moveHandler, true);
  const loop = () => { if (!w.active) return; if (w.tDown !== null && w.tChange === null) { let changed = false; if (kind === 'pan') { changed = getComputedStyle(surface).transform !== w.initial; } else { const r = target.getBoundingClientRect(); changed = Math.abs(r.x - w.initial.x) > 0.5 || Math.abs(r.y - w.initial.y) > 0.5; } if (changed) w.tChange = performance.now(); } requestAnimationFrame(loop); };
  requestAnimationFrame(loop);
  window.__stopActionWatch = () => { w.active = false; document.removeEventListener('pointerdown', downHandler, true); document.removeEventListener('pointerup', upHandler, true); document.removeEventListener('pointermove', moveHandler, true); return {kind:w.kind, targetId:w.targetId, tDown:w.tDown, tUp:w.tUp, tChange:w.tChange, moves:w.moves, initial:w.initial}; };
  return {ok:true, initial:w.initial};
}
'''

JS_INSTALL_ZOOM = r'''
() => {
  const surface = document.querySelector('.board-surface'); const vp = document.querySelector('.board-viewport');
  if (!surface || !vp) return {ok:false, error:'surface/viewport missing'};
  const initial = getComputedStyle(surface).transform; const initialScale = new DOMMatrix(initial).a;
  const w = window.__zoomWatch = {active:true, firstWheel:null, styleMutated:null, rafChanged:null, initial, framesAfterFirst:0, wheelCount:0, minScale:initialScale, maxScale:initialScale};
  const wheelHandler = (e) => { if (w.firstWheel === null) w.firstWheel = performance.now(); w.wheelCount++; };
  vp.addEventListener('wheel', wheelHandler, {capture:true, passive:true});
  const mo = new MutationObserver(() => { if (w.firstWheel !== null && w.styleMutated === null) w.styleMutated = performance.now(); });
  mo.observe(surface, {attributes:true, attributeFilter:['style']});
  const loop = () => { if (!w.active) return; if (w.firstWheel !== null) { w.framesAfterFirst++; const tr = getComputedStyle(surface).transform; const s = new DOMMatrix(tr).a; if (s < w.minScale) w.minScale = s; if (s > w.maxScale) w.maxScale = s; if (w.rafChanged === null && tr !== w.initial) w.rafChanged = performance.now(); } requestAnimationFrame(loop); };
  requestAnimationFrame(loop);
  window.__stopZoomWatch = () => { w.active = false; mo.disconnect(); vp.removeEventListener('wheel', wheelHandler, true); return {firstWheel:w.firstWheel, styleMutated:w.styleMutated, rafChanged:w.rafChanged, framesAfterFirst:w.framesAfterFirst, wheelCount:w.wheelCount, initial:w.initial, final:getComputedStyle(surface).transform, minScale:w.minScale, maxScale:w.maxScale}; };
  return {ok:true, initial, initialScale};
}
'''

JS_FIND_CARD = r'''
(ids) => { const vp = document.querySelector('.board-viewport').getBoundingClientRect(); for (const id of ids) { const e = document.querySelector('[data-im="card"][data-card-id="' + id + '"]'); if (!e) continue; const r = e.getBoundingClientRect(); if (r.width > 0 && r.left >= vp.left + 4 && r.right <= vp.right - 4 && r.top >= vp.top + 4 && r.bottom <= vp.bottom - 4) { const x = r.x + r.width/2, y = r.y + r.height/2; const hit = document.elementFromPoint(x, y); if (hit && hit.closest('[data-im="card"][data-card-id="' + id + '"]')) return {id, rect:{x:r.x,y:r.y,w:r.width,h:r.height}, x, y}; } } return null; }
'''

JS_FIND_GROUP = r'''
() => { const vp = document.querySelector('.board-viewport').getBoundingClientRect(); const groups = [...document.querySelectorAll('[data-im="group"]')]; for (const g of groups) { const head = g.querySelector('[data-im="group-head"]'); if (!head) continue; const hr = head.getBoundingClientRect(); if (hr.width <= 0 || hr.height <= 0) continue; const handle = g.querySelector('[data-im="group-drag-handle"]'); let pt = null; if (handle) { const r = handle.getBoundingClientRect(); if (r.width > 0 && r.height > 0) { const x = r.x + r.width/2, y = r.y + r.height/2; if (x >= vp.left+4 && x <= vp.right-4 && y >= vp.top+4 && y <= vp.bottom-4) { const hit = document.elementFromPoint(x, y); if (hit && hit.closest('[data-im="group-head"]') && !hit.closest('input,textarea,select,button,a')) pt = {x, y}; } } } if (!pt) { for (let x = hr.left + 8; x < hr.right - 8; x += 8) { const y = hr.top + hr.height/2; if (x < vp.left+4 || x > vp.right-4 || y < vp.top+4 || y > vp.bottom-4) continue; const hit = document.elementFromPoint(x, y); if (hit && hit.closest('[data-im="group-head"]') && !hit.closest('input,textarea,select,button,a')) { pt = {x, y}; break; } } } if (pt) { const gr = g.getBoundingClientRect(); return {id: g.getAttribute('data-group-id'), group:{x:gr.x,y:gr.y,w:gr.width,h:gr.height}, head:{x:hr.x,y:hr.y,w:hr.width,h:hr.height}, x:pt.x, y:pt.y}; } } return null; }
'''

JS_FIND_BLANK = r'''
() => { const vp = document.querySelector('.board-viewport'); const r = vp.getBoundingClientRect(); for (let y = r.bottom - 120; y > r.top + 20; y -= 12) { for (let x = r.left + 60; x < r.right - 60; x += 12) { const e = document.elementFromPoint(x, y); if (e === vp || (e && e.classList && (e.classList.contains('board-viewport') || e.classList.contains('board-surface')))) return {x, y, target: e.className || e.tagName}; } } return null; }
'''

JS_INSTALL_CLICK = r'''
(args) => {
  const selector = args.selector; const condition = args.condition;
  const w = window.__clickWatch = {clickAt:null, visibleAt:null, done:false, error:null, start:performance.now()};
  const handler = (e) => { if (e.target && e.target.closest && e.target.closest(selector)) w.clickAt = performance.now(); };
  document.addEventListener('click', handler, true);
  const cond = new Function('return (' + condition + ');');
  const loop = () => { if (w.done) return; if (w.clickAt !== null && cond()) { w.visibleAt = performance.now(); w.done = true; return; } if (performance.now() - w.start > 30000) { w.error = 'click wait timeout'; w.done = true; return; } requestAnimationFrame(loop); };
  requestAnimationFrame(loop);
  window.__stopClickWatch = () => { document.removeEventListener('click', handler, true); return {clickAt:w.clickAt, visibleAt:w.visibleAt, done:w.done, error:w.error}; };
  return {ok:true};
}
'''

def _stats(vals):
    vals = [float(v) for v in vals if isinstance(v, (int, float))]
    if not vals: return None
    s = sorted(vals); n = len(s)
    def pct(p):
        if n == 1: return s[0]
        import math
        k = (n - 1) * p; f = int(k); c = min(f + 1, n - 1); return s[f] + (s[c] - s[f]) * (k - f)
    return {'n': n, 'median': round(statistics.median(s), 3), 'min': round(s[0], 3), 'max': round(s[-1], 3), 'p25': round(pct(0.25), 3), 'p75': round(pct(0.75), 3), 'p95': round(pct(0.95), 3), 'mean': round(sum(s)/n, 3), 'stdev': round(statistics.stdev(s), 3) if n > 1 else 0.0}

def summarize_timeline(timeline):
    if not timeline or len(timeline) < 2: return {'ms': 0.0, 'intervals': [], 'maxFrameGapMs': 0.0, 'over33': 0, 'over50': 0, 'longTasks': [], 'meanMs': 0.0}
    d = [round(b - a, 3) for a, b in zip(timeline, timeline[1:])]
    return {'ms': round(timeline[-1] - timeline[0], 3), 'intervals': d, 'maxFrameGapMs': round(max(d), 3), 'over33': sum(1 for x in d if x > 100/3), 'over50': sum(1 for x in d if x > 50), 'longTasks': [x for x in d if x > 50], 'meanMs': round(sum(d)/len(d), 3)}

def classify_proc(name):
    n = (name or '').lower()
    if n in ('qio-b.exe', 'qio-t.exe', 'qio-s.exe', 'qio.exe'): return 'qio_main'
    if 'qio-backend' in n: return 'backend'
    if 'msedgewebview2' in n: return 'webview2'
    return 'other'

def proc_tree(root_pid):
    try:
        root = psutil.Process(root_pid); procs = [root] + root.children(recursive=True)
    except psutil.NoSuchProcess:
        return []
    return procs

def snapshot_processes(root_pid):
    rows = []; cats = {}
    for p in proc_tree(root_pid):
        try:
            with p.oneshot():
                mi = p.memory_info(); ct = p.cpu_times(); name = p.name(); cat = classify_proc(name)
                row = {'pid': p.pid, 'ppid': p.ppid(), 'name': name, 'category': cat, 'rss': int(mi.rss), 'private': int(getattr(mi, 'private', 0)), 'pagefile': int(getattr(mi, 'pagefile', 0)), 'peak_wset': int(getattr(mi, 'peak_wset', 0)), 'peak_pagefile': int(getattr(mi, 'peak_pagefile', 0)), 'cpu_user': round(ct.user, 4), 'cpu_system': round(ct.system, 4), 'threads': p.num_threads(), 'handles': p.num_handles() if hasattr(p, 'num_handles') else None}
                rows.append(row)
                c = cats.setdefault(cat, {'count': 0, 'rss': 0, 'private': 0, 'pagefile': 0, 'cpu_user': 0.0, 'cpu_system': 0.0})
                c['count'] += 1; c['rss'] += row['rss']; c['private'] += row['private']; c['pagefile'] += row['pagefile']; c['cpu_user'] += row['cpu_user']; c['cpu_system'] += row['cpu_system']
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    return {'ts': now_iso(), 'rootPid': root_pid, 'processes': rows, 'categories': cats, 'totalRss': sum(r['rss'] for r in rows), 'totalPrivate': sum(r['private'] for r in rows), 'note': 'Working sets are not exclusive physical memory; private bytes are private commit; GPU shared memory is shared.'}

def cpu_times_by_cat(root_pid):
    out = {}
    for p in proc_tree(root_pid):
        try:
            ct = p.cpu_times(); cat = classify_proc(p.name()); out[cat] = out.get(cat, 0.0) + ct.user + ct.system
        except (psutil.NoSuchProcess, psutil.AccessDenied): pass
    return out

def gpu_counters(pids):
    try:
        ps = subprocess.run(['powershell', '-NoProfile', '-Command', "$ErrorActionPreference='SilentlyContinue'; Get-Counter '\\GPU Engine(*)\\Utilization Percentage','\\GPU Process Memory(*)\\Dedicated Usage','\\GPU Process Memory(*)\\Shared Usage' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty CounterSamples | Select-Object Path,InstanceName,CookedValue | ConvertTo-Json -Compress"], capture_output=True, text=True, timeout=20, encoding='utf-8', errors='ignore')
        txt = (ps.stdout or '').strip()
        if not txt: return {'ok': False, 'error': 'no counter output', 'stderr': (ps.stderr or '')[:200]}
        vals = json.loads(txt)
        if isinstance(vals, dict): vals = [vals]
        res = {}
        for v in vals:
            m = re.search(r'pid_(\d+)', v.get('InstanceName', '') or '')
            if m and int(m.group(1)) in pids:
                pid = int(m.group(1)); e = res.setdefault(str(pid), {'util': 0.0, 'dedicated': 0.0, 'shared': 0.0})
                path = (v.get('Path') or '').lower()
                if 'utilization' in path: e['util'] += float(v.get('CookedValue') or 0)
                elif 'dedicated' in path: e['dedicated'] += float(v.get('CookedValue') or 0)
                elif 'shared' in path: e['shared'] += float(v.get('CookedValue') or 0)
        return {'ok': True, 'byPid': res, 'totals': {'util': round(sum(x['util'] for x in res.values()), 3), 'dedicated': round(sum(x['dedicated'] for x in res.values()), 1), 'shared': round(sum(x['shared'] for x in res.values()), 1)}}
    except Exception as ex:
        return {'ok': False, 'error': str(ex)[:200]}

def collect_stage_resources(root_pid, label, gpu=True, cpu_sample_s=0.5):
    snap = snapshot_processes(root_pid); snap['label'] = label
    if gpu:
        pids = {r['pid'] for r in snap['processes']}; snap['gpu'] = gpu_counters(pids)
    # CPU percent over a short interval by category
    t0 = time.time(); c0 = cpu_times_by_cat(root_pid); sys0 = psutil.cpu_percent(interval=None)
    time.sleep(cpu_sample_s); c1 = cpu_times_by_cat(root_pid); sys1 = psutil.cpu_percent(interval=None); dt = max(time.time() - t0, 1e-6)
    snap['cpuPercent'] = {k: round((c1.get(k, 0) - c0.get(k, 0)) / dt * 100, 2) for k in sorted(set(c0) | set(c1))}
    snap['cpuPercentTotal'] = round(sum((c1.get(k, 0) - c0.get(k, 0)) for k in set(c0) | set(c1)) / dt * 100, 2)
    snap['systemCpuPercent'] = round(sys1, 2)
    return snap

class Session:
    def __init__(self, version, data_dir, webview_dir, port, fake_provider=None):
        self.version = version; self.data_dir = Path(data_dir); self.webview_dir = Path(webview_dir); self.port = port; self.fake_provider = fake_provider
        self.proc = None; self.state = None; self.pw = None; self.browser = None; self.page = None; self.api = None; self.cdp = None; self.page_errors = []
    def start(self, timeout=60):
        self.proc, self.state = H.launch(NATIVE[self.version], self.data_dir, self.webview_dir, self.port)
        self.cdp_version = H.wait_cdp(self.port, timeout=timeout, proc=self.proc)
        self.pw = sync_playwright().start(); self.browser, pages = H.connect_page(self.pw, self.port, timeout=30); self.page = pages[0]
        self.page_errors = []; self.page.on('pageerror', lambda e: self.page_errors.append(str(e)[:300]))
        self.page.wait_for_function("()=>document.body.innerText.length>0", timeout=30000)
        self.page.wait_for_timeout(500)
        self.api = H.BackendAPI(self.page)
        self.ensure_onboarding()
        has_onboarding = self.page.evaluate("()=>!!document.querySelector('.onboarding, [role=\"dialog\"][aria-label=\"首次引导\"]')")
        if has_onboarding:
            self.page.reload()
        try:
            self.page.wait_for_function("()=>document.querySelector('#composer-input')?.offsetWidth>0", timeout=6000)
        except Exception:
            self.page.reload(); self.page.wait_for_function("()=>document.querySelector('#composer-input')?.offsetWidth>0", timeout=30000)
        self.page.wait_for_timeout(300)
        self.cdp = self.page.context.new_cdp_session(self.page); self.cdp.send('Performance.enable')
        self.page.evaluate(JS_INSTALL)
        return self
    def ensure_onboarding(self):
        try:
            creds = self.api.req('/api/credentials')
            existing = creds.get('credentials', creds if isinstance(creds, list) else []) if isinstance(creds, (dict, list)) else []
            if not existing:
                created = self.api.req('/api/credentials', {'provider': 'custom', 'endpoint': 'http://127.0.0.1:8734/v1', 'secret': 'sk-qio-synthetic-local-only', 'default_model': 'fake-model', 'tags': ['main-loop']})
                kid = created.get('key_id') or created.get('id') or (created.get('credential') or {}).get('id')
                if kid: self.api.req('/api/models/default', {'credential_id': kid, 'model_id': 'fake-model'})
        except Exception as ex:
            self.page_errors.append('credential seed: ' + str(ex)[:200])
        for pth, body in [('seen', {}), ('complete', {}), ('hint', {'dismissed': True})]:
            try: self.api.req('/api/onboarding/' + pth, body)
            except Exception as ex: self.page_errors.append('onboarding ' + pth + ': ' + str(ex)[:150])
    def stop(self):
        try:
            if self.browser: self.browser.close()
        except Exception: pass
        try:
            if self.pw: self.pw.stop()
        except Exception: pass
        if self.proc is not None:
            try: H.kill_tree(self.proc.pid)
            except Exception: pass
        self.proc = None; self.browser = None; self.pw = None; self.page = None; self.cdp = None
    def metrics(self):
        try:
            ms = self.cdp.send('Performance.getMetrics')['metrics']; return {m['name']: m['value'] for m in ms}
        except Exception as ex: return {'error': str(ex)[:200]}
    def heap(self):
        try: return self.cdp.send('Runtime.getHeapUsage')
        except Exception as ex: return {'error': str(ex)[:200]}
    def dom_counters(self):
        try: return self.cdp.send('Memory.getDOMCounters')
        except Exception as ex: return {'error': str(ex)[:200]}
    def metric_delta(self, before, after):
        out = {}
        for k in sorted(set(before) | set(after)):
            if k in ('Timestamp', 'error'): continue
            a = before.get(k); b = after.get(k)
            if isinstance(a, (int, float)) and isinstance(b, (int, float)): out[k] = round(b - a, 6)
        return out
    def get_state(self, bid): return self.api.req('/api/interactive/boards/%s/state' % bid)
    def reset_board(self, ds, bid, expected_digest=None):
        t0 = time.perf_counter(); cur = self.get_state(bid); seq = int(cur.get('seq') or 0)
        payload = DS.state_payload(ds, bid, seq)
        put = self.api.req('/api/interactive/boards/%s/state' % bid, {'state': payload, 'reason': 'agent-b-formal-reset'}, method='PUT')
        put_ms = round((time.perf_counter() - t0) * 1000, 2)
        st = self.get_state(bid); digest = DS.digest_state(st['state'], ds['view'])
        if expected_digest is not None and digest['semanticSha256'] != expected_digest: raise RuntimeError('digest mismatch after reset: ' + digest['semanticSha256'] + ' != ' + expected_digest)
        if digest['counts'] != ds['expected']: raise RuntimeError('count mismatch after reset: ' + str(digest['counts']) + ' != ' + str(ds['expected']))
        return {'putMs': put_ms, 'seqBefore': seq, 'seqAfter': st.get('seq'), 'digest': digest, 'state': st['state']}
    def set_view(self, bid, view):
        self.page.evaluate("""(args)=>{ localStorage.clear(); localStorage.setItem('qio-board-view:'+args.bid, JSON.stringify(args.view)); localStorage.setItem('qio-board-hint-seen','1'); }""", {'bid': bid, 'view': view})
    def enter_interactive(self, ds):
        self.page.evaluate("c=>{window.__expectedCounts=c;}", ds['expected'])
        self.page.evaluate(JS_MOUNT_WATCH)
        t0 = time.perf_counter(); self.page.locator('[data-target-mode="interactive"]').click()
        self.page.wait_for_function("()=>window.__mountWatch && window.__mountWatch.done", timeout=65000)
        driver_ms = round((time.perf_counter() - t0) * 1000, 2)
        w = self.page.evaluate("()=>window.__mountWatch")
        if w.get('error'): raise RuntimeError('mount watch error: ' + str(w))
        if w.get('clickAt') is None: raise RuntimeError('mode click not observed')
        out = {'driverMs': driver_ms, 'enterInteractiveMs': round(w['boardAt'] - w['clickAt'], 3), 'mountStableMs': round(w['stableAt'] - w['boardAt'], 3), 'mountTotalMs': round(w['stableAt'] - w['clickAt'], 3), 'counts': w['counts'], 'toolbarVisible': w['toolbarVisible'], 'stableFrames': w['stableFrames'], 'boardAt': w['boardAt'], 'stableAt': w['stableAt']}
        self.page.wait_for_timeout(120)
        self.viewport_origin = self.page.evaluate("()=>{const r=document.querySelector('.board-viewport').getBoundingClientRect(); return {left:r.left, top:r.top, width:r.width, height:r.height};}")
        self.view = ds['view']
        return out
    def install_saves(self):
        self.page.evaluate("()=>{ window.__resetSaves(); }"); self.page.evaluate(JS_INSTALL)
    def saves(self): return self.page.evaluate("()=>JSON.parse(JSON.stringify(window.__saves))")
    def wait_save_idle(self, timeout=10000, require_issued=True, since=None):
        t0 = time.perf_counter(); last = None
        def done(s):
            if s.get('pending', 0) != 0: return False
            if require_issued and s.get('issued', 0) <= 0: return False
            if since is not None:
                return any(e.get('kind') == 'completed' and (e.get('t') or 0) > since for e in (s.get('events') or []))
            return True
        while time.perf_counter() - t0 < timeout / 1000:
            s = self.saves(); last = s
            if done(s):
                self.page.wait_for_timeout(80); s2 = self.saves()
                if done(s2): return {'waitedMs': round((time.perf_counter() - t0) * 1000, 2), 'saves': s2}
            self.page.wait_for_timeout(40)
        return {'waitedMs': round((time.perf_counter() - t0) * 1000, 2), 'saves': last, 'timeout': True}
    def find_card(self, ids): return self.page.evaluate(JS_FIND_CARD, ids)
    def find_group(self): return self.page.evaluate(JS_FIND_GROUP)
    def find_blank(self): return self.page.evaluate(JS_FIND_BLANK)
    def _action_common(self, kind, target_id, start_xy, moves, step_ms=16, settle_ms=100, wait_save=False, save_timeout=10000):
        self.page.evaluate("()=>{ window.__resetLongTasks(); }")
        self.page.evaluate(JS_INSTALL_ACTION, {'kind': kind, 'targetId': target_id})
        m0 = self.metrics(); h0 = self.heap(); d0 = self.dom_counters(); c0 = cpu_times_by_cat(self.proc.pid); t_wall0 = time.perf_counter()
        self.page.evaluate("()=>window.__startFrames()")
        self.page.mouse.move(start_xy[0], start_xy[1]); self.page.wait_for_timeout(80)
        self.page.mouse.down(); self.page.wait_for_timeout(30)
        for dx, dy in moves:
            self.page.mouse.move(start_xy[0] + dx, start_xy[1] + dy); self.page.wait_for_timeout(step_ms)
        self.page.mouse.up(); self.page.wait_for_timeout(settle_ms)
        timeline = self.page.evaluate("()=>window.__endFrames()")
        wall_ms = round((time.perf_counter() - t_wall0) * 1000, 2)
        w = self.page.evaluate("()=>window.__stopActionWatch()")
        m1 = self.metrics(); h1 = self.heap(); d1 = self.dom_counters(); c1 = cpu_times_by_cat(self.proc.pid); dt = max((time.perf_counter() - t_wall0), 1e-6)
        tl = summarize_timeline(timeline); longtasks = self.page.evaluate("()=>window.__longTasks.slice()")
        out = {'kind': kind, 'targetId': target_id, 'initialTransform': w.get('initial') if kind == 'pan' else None, 'driverWallMs': wall_ms, 'ms': round(w['tUp'] - w['tDown'], 3) if w.get('tDown') is not None and w.get('tUp') is not None else None, 'firstResponseMs': round(w['tChange'] - w['tDown'], 3) if w.get('tChange') is not None and w.get('tDown') is not None else None, 'tDown': w.get('tDown'), 'tUp': w.get('tUp'), 'tChange': w.get('tChange'), 'pointerMoves': w.get('moves'), 'timelineMs': tl['ms'], 'frameIntervals': tl['intervals'], 'maxFrameGapMs': tl['maxFrameGapMs'], 'over33': tl['over33'], 'over50': tl['over50'], 'longTasks': longtasks, 'metricsDelta': self.metric_delta(m0, m1), 'heapBefore': h0, 'heapAfter': h1, 'domBefore': d0, 'domAfter': d1, 'cpuPercentByCategory': {k: round((c1.get(k, 0) - c0.get(k, 0)) / dt * 100, 2) for k in sorted(set(c0) | set(c1))}, 'cpuPercentTotal': round(sum((c1.get(k, 0) - c0.get(k, 0)) for k in set(c0) | set(c1)) / dt * 100, 2)}
        if wait_save:
            out['saveWait'] = self.wait_save_idle(timeout=save_timeout, require_issued=True, since=out.get('tUp'))
        return out
    def measure_drag_card(self, ds, wait_save=True):
        ids = ['c0001','c0002','c0003','c0004'] if ds['expected']['groups'] > 0 else ['c%04d' % i for i in range(1, min(ds['expected']['cards'], 20) + 1)]
        target = self.find_card(ids)
        if not target: raise RuntimeError('no visible ungrouped card for dragCard')
        dx, dy = -60.0, -40.0; steps = 10; moves = [(dx * i / steps, dy * i / steps) for i in range(1, steps + 1)]
        out = self._action_common('dragCard', target['id'], (target['x'], target['y']), moves, wait_save=wait_save)
        out['target'] = target; out['trajectory'] = {'dx': dx, 'dy': dy, 'steps': steps, 'stepMs': 16}
        # DOM check
        dom = self.page.evaluate("id=>{const e=document.querySelector('[data-im=\"card\"][data-card-id=\"'+id+'\"]'); const r=e.getBoundingClientRect(); return {rect:{x:r.x,y:r.y,w:r.width,h:r.height}, style:e.getAttribute('style'), cls:e.className};}", target['id'])
        out['domAfter'] = dom
        out['domMoved'] = bool(abs(dom['rect']['x'] - target['rect']['x']) > 1 or abs(dom['rect']['y'] - target['rect']['y']) > 1)
        if wait_save:
            st = self.get_state(self.board_id); card = next(c for c in st['state']['cards'] if c['id'] == target['id']); out['stateAfter'] = {'seq': st.get('seq'), 'x': card['x'], 'y': card['y']}
            vx, vy, vs = self.view['x'], self.view['y'], self.view['scale']
            exp_x = (target['rect']['x'] - self.viewport_origin['left'] - vx) / vs + dx / vs; exp_y = (target['rect']['y'] - self.viewport_origin['top'] - vy) / vs + dy / vs
            out['expectedState'] = {'x': round(exp_x, 2), 'y': round(exp_y, 2)}
            out['stateMoved'] = bool(abs(card['x'] - exp_x) < 2 and abs(card['y'] - exp_y) < 2)
        out['valid'] = bool(out.get('ms') is not None and out.get('firstResponseMs') is not None and out.get('domMoved') and (not wait_save or out.get('stateMoved')))
        return out
    def measure_drag_group(self, ds, wait_save=True):
        target = self.find_group()
        if not target: raise RuntimeError('no visible group for dragGroup')
        dx, dy = -60.0, -40.0; steps = 10; moves = [(dx * i / steps, dy * i / steps) for i in range(1, steps + 1)]
        out = self._action_common('dragGroup', target['id'], (target['x'], target['y']), moves, wait_save=wait_save)
        out['target'] = target; out['trajectory'] = {'dx': dx, 'dy': dy, 'steps': steps, 'stepMs': 16}
        dom = self.page.evaluate("id=>{const g=document.querySelector('[data-im=\"group\"][data-group-id=\"'+id+'\"]'); const r=g.getBoundingClientRect(); return {rect:{x:r.x,y:r.y,w:r.width,h:r.height}, style:g.getAttribute('style')};}", target['id'])
        out['domAfter'] = dom; out['domMoved'] = bool(abs(dom['rect']['x'] - target['group']['x']) > 1 or abs(dom['rect']['y'] - target['group']['y']) > 1)
        if wait_save:
            st = self.get_state(self.board_id); g = next(x for x in st['state']['groups'] if x['id'] == target['id']); out['stateAfter'] = {'seq': st.get('seq'), 'x': g['x'], 'y': g['y']}
            vx, vy, vs = self.view['x'], self.view['y'], self.view['scale']
            exp_x = (target['group']['x'] - self.viewport_origin['left'] - vx) / vs + dx / vs; exp_y = (target['group']['y'] - self.viewport_origin['top'] - vy) / vs + dy / vs
            out['expectedState'] = {'x': round(exp_x, 2), 'y': round(exp_y, 2)}
            out['stateMoved'] = bool(abs(g['x'] - exp_x) < 2 and abs(g['y'] - exp_y) < 2)
        out['valid'] = bool(out.get('ms') is not None and out.get('firstResponseMs') is not None and out.get('domMoved') and (not wait_save or out.get('stateMoved')))
        return out
    def measure_pan(self, ds, wait_save=False, steps=8, settle_ms=100):
        pt = self.find_blank()
        if not pt: raise RuntimeError('no blank viewport point for pan')
        dx, dy = 90.0, 55.0; moves = [(dx * i / steps, dy * i / steps) for i in range(1, steps + 1)]
        out = self._action_common('pan', '', (pt['x'], pt['y']), moves, settle_ms=settle_ms, wait_save=wait_save)
        out['target'] = pt; out['trajectory'] = {'dx': dx, 'dy': dy, 'steps': steps, 'stepMs': 16, 'settleMs': settle_ms}
        after = self.page.evaluate("()=>{const s=document.querySelector('.board-surface'); return {style:s.getAttribute('style'), transform:getComputedStyle(s).transform};}")
        out['domAfter'] = after; out['transformChanged'] = bool(out.get('initialTransform') and after['transform'] != out.get('initialTransform'))
        def _mat(t):
            m = re.search(r'matrix\(([^)]+)\)', t or ''); return [float(x) for x in m.group(1).split(',')] if m else None
        mi = _mat(out.get('initialTransform')); ma = _mat(after['transform'])
        out['transformDelta'] = {'dx': round(ma[4] - mi[4], 3), 'dy': round(ma[5] - mi[5], 3)} if mi and ma else None
        out['panMoved'] = bool(out['transformDelta'] and abs(out['transformDelta']['dx'] - dx) < 2 and abs(out['transformDelta']['dy'] - dy) < 2)
        out['valid'] = bool(out.get('ms') is not None and out.get('firstResponseMs') is not None and out.get('transformChanged') and out.get('panMoved'))
        return out
    def measure_zoom(self, ds, wait_save=False):
        pt = self.find_blank()
        if not pt: raise RuntimeError('no blank viewport point for zoom')
        self.page.mouse.move(pt['x'], pt['y']); self.page.wait_for_timeout(100)
        self.page.evaluate("()=>{ window.__resetLongTasks(); }")
        self.page.evaluate(JS_INSTALL_ZOOM)
        m0 = self.metrics(); h0 = self.heap(); d0 = self.dom_counters(); c0 = cpu_times_by_cat(self.proc.pid); s0 = self.saves(); t_wall0 = time.perf_counter()
        self.page.evaluate("()=>window.__startFrames()")
        for i in range(6):
            self.page.mouse.wheel(0, -120 if i < 3 else 120); self.page.wait_for_timeout(30)
        timeline = self.page.evaluate("()=>window.__endFrames()")
        wall_ms = round((time.perf_counter() - t_wall0) * 1000, 2)
        w = self.page.evaluate("()=>window.__stopZoomWatch()")
        m1 = self.metrics(); h1 = self.heap(); d1 = self.dom_counters(); c1 = cpu_times_by_cat(self.proc.pid); s1 = self.saves(); dt = max((time.perf_counter() - t_wall0), 1e-6)
        tl = summarize_timeline(timeline); longtasks = self.page.evaluate("()=>window.__longTasks.slice()")
        out = {'kind': 'zoom', 'target': pt, 'driverWallMs': wall_ms, 'ms': tl['ms'], 'timelineMs': tl['ms'], 'frameIntervals': tl['intervals'], 'maxFrameGapMs': tl['maxFrameGapMs'], 'over33': tl['over33'], 'over50': tl['over50'], 'longTasks': longtasks, 'firstWheelToStyleMutationMs': round(w['styleMutated'] - w['firstWheel'], 3) if w.get('styleMutated') is not None and w.get('firstWheel') is not None else None, 'firstWheelToRafChangedMs': round(w['rafChanged'] - w['firstWheel'], 3) if w.get('rafChanged') is not None and w.get('firstWheel') is not None else None, 'framesAfterFirst': w.get('framesAfterFirst'), 'wheelCount': w.get('wheelCount'), 'initialTransform': w.get('initial'), 'finalTransform': w.get('final'), 'minScale': round(w.get('minScale'), 5) if w.get('minScale') is not None else None, 'maxScale': round(w.get('maxScale'), 5) if w.get('maxScale') is not None else None, 'metricsDelta': self.metric_delta(m0, m1), 'heapBefore': h0, 'heapAfter': h1, 'domBefore': d0, 'domAfter': d1, 'cpuPercentByCategory': {k: round((c1.get(k, 0) - c0.get(k, 0)) / dt * 100, 2) for k in sorted(set(c0) | set(c1))}, 'cpuPercentTotal': round(sum((c1.get(k, 0) - c0.get(k, 0)) for k in set(c0) | set(c1)) / dt * 100, 2), 'savesBefore': s0, 'savesAfter': s1, 'pendingAtStart': s0.get('pending', 0), 'pendingAtEnd': s1.get('pending', 0), 'savesDuringZoom': s1.get('issued', 0) - s0.get('issued', 0)}
        out['scaleBefore'] = round(parse_scale(w.get('initial')), 4); out['scaleAfter'] = round(parse_scale(w.get('final')), 4)
        out['gc'] = {'metricsGCEvents': out['metricsDelta'].get('GCEvents'), 'heapUsedBefore': (h0 or {}).get('usedSize'), 'heapUsedAfter': (h1 or {}).get('usedSize'), 'heapDelta': ((h1 or {}).get('usedSize') - (h0 or {}).get('usedSize')) if isinstance((h0 or {}).get('usedSize'), (int, float)) and isinstance((h1 or {}).get('usedSize'), (int, float)) else None, 'note': 'GCEvents from CDP Performance.getMetrics when exposed; heap delta from Runtime.getHeapUsage; no forced GC during measurement.'}
        out['valid'] = bool(out.get('ms') is not None and out.get('ms') > 0 and out.get('firstWheelToRafChangedMs') is not None and out.get('wheelCount') == 6 and out.get('maxScale') is not None and out.get('minScale') is not None and abs(out['maxScale'] - out['minScale']) > 0.01)
        if wait_save: out['saveWait'] = self.wait_save_idle(timeout=10000, require_issued=True)
        return out
    def click_and_wait(self, selector, condition):
        self.page.evaluate(JS_INSTALL_CLICK, {'selector': selector, 'condition': condition})
        t0 = time.perf_counter(); self.page.locator(selector).first.click()
        self.page.wait_for_function("()=>window.__clickWatch && window.__clickWatch.done", timeout=35000)
        driver_ms = round((time.perf_counter() - t0) * 1000, 2)
        w = self.page.evaluate("()=>window.__stopClickWatch()")
        if w.get('error'): raise RuntimeError('click watch error: ' + str(w))
        return {'driverMs': driver_ms, 'ms': round(w['visibleAt'] - w['clickAt'], 3) if w.get('visibleAt') is not None and w.get('clickAt') is not None else None, 'clickAt': w.get('clickAt'), 'visibleAt': w.get('visibleAt')}
    def back_to_conversation(self):
        out = self.click_and_wait('[data-target-mode="conversation"]', "document.querySelector('#composer-input') && document.querySelector('#composer-input').offsetWidth > 0")
        self.page.wait_for_timeout(250); out['valid'] = bool(out.get('ms') is not None); return out
    def enter_settings(self):
        out = self.click_and_wait('button[aria-label="设置"]', "document.querySelector('[data-testid=\"settings-back\"]') && document.querySelector('[data-testid=\"settings-back\"]').offsetWidth > 0")
        self.page.wait_for_timeout(250); out['valid'] = bool(out.get('ms') is not None); return out
    def back_from_settings(self):
        out = self.click_and_wait('[data-testid="settings-back"]', "document.querySelector('#composer-input') && document.querySelector('#composer-input').offsetWidth > 0")
        self.page.wait_for_timeout(250); out['valid'] = bool(out.get('ms') is not None); return out

def parse_scale(transform):
    if not transform: return 1.0
    m = re.search(r'matrix\(([^)]+)\)', transform)
    if m:
        parts = [float(x) for x in m.group(1).split(',')]
        if len(parts) >= 1: return parts[0]
    return 1.0

def new_scale(transform): return parse_scale(transform)

def find_board_id(session):
    boards = session.api.req('/api/interactive/boards').get('boards', [])
    return next((b['id'] for b in boards if b['id'] != 'board_default'), 'board_default')

def prepare_board_id(version, data_dir, webview_dir, port, fake_provider=None):
    s = Session(version, data_dir, webview_dir, port, fake_provider)
    try:
        s.start(); s.page.locator('[data-target-mode="interactive"]').click(); s.page.wait_for_function("()=>document.querySelector('[data-im=\"board\"]')", timeout=30000); s.page.wait_for_timeout(800)
        bid = find_board_id(s); return bid
    finally: s.stop()

if __name__ == '__main__':
    print('qio_formal module')