# -*- coding: utf-8 -*-
"""Agent F closeout shared harness (Phase 3B closeout, R6/R7/R8).

No production code is imported here. Raw measurements stay under the shared local closeout dir;
the repository receives only scripts and compact summaries.
"""
from __future__ import annotations
import os, sys, json, time, math, hashlib, argparse, datetime, platform, socket, subprocess, shutil, urllib.request, urllib.error, urllib.parse, re, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path: sys.path.insert(0, str(HERE))
import phase3b_f_core as CORE
import phase3b_f_runtime as R
import phase3b_f_browser as B
import phase3b_f_formal as F
import phase3b_f_fixtures as FX

CLOSEOUT = Path(os.environ.get('QIO_F_CLOSEOUT', r'D:\qio-dev\QIO_Phase3B_Closeout'))
SHARED = CLOSEOUT / 'shared'
RAW = CLOSEOUT / 'raw'
SHOTS = CLOSEOUT / 'screenshots'
REPORTS = CLOSEOUT / 'reports'
MANIFEST = CLOSEOUT / 'manifest'
BACKEND_SRC = Path(os.environ.get('QIO_F_BACKEND_SRC', r'D:\qio-dev\worktrees\qio-p3b-lead\backend\src'))
BACKEND_PY = Path(os.environ.get('QIO_F_BACKEND_PY', r'D:\qio-dev\qio\backend\.venv\Scripts\python.exe'))
PROBE_PY = Path(os.environ.get('QIO_F_PROBE_PY', r'C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe'))
MODEL_CACHE_SRC = Path(os.environ.get('QIO_F_MODEL_CACHE_SRC', r'D:\qio-dev\worktrees\qio-p3b-f\.evidence\phase3b-f\runtime\model-cache\bge-small-zh-v1.5'))

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')
def ensure_dir(p): p = Path(p); p.mkdir(parents=True, exist_ok=True); return p
def read_json(p): return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def write_json(p, obj):
    p = Path(p); ensure_dir(p.parent); p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8'); return str(p)
def sha256_file(p):
    h = hashlib.sha256(); p = Path(p)
    if not p.is_file(): return None
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()
def now_sec(): return time.monotonic()
def backend_port():
    """Isolated loopback port for this harness run (never collide with concurrent agents/worktrees on 8734)."""
    return int(os.environ.get('QIO_F_BACKEND_PORT') or R.free_port())

# ---------------------------------------------------------------------------
# Provenance / identities
# ---------------------------------------------------------------------------
def load_versions(path=None):
    """manifest/versions.json written by Lead (or caller). Never guesses a final T identity."""
    p = Path(path) if path else MANIFEST / 'versions.json'
    if not p.exists(): raise RuntimeError('versions manifest not found: %s' % p)
    d = read_json(p)
    return d
def version_entry(ver, versions=None):
    versions = versions or load_versions()
    v = versions.get('versions', versions).get(ver) if 'versions' in versions else versions.get(ver)
    if not isinstance(v, dict): raise RuntimeError('version %s not in manifest' % ver)
    return v
def dist_path(ver, versions=None):
    v = version_entry(ver, versions); return Path(v.get('distDir') or v.get('dist') or v['distDir'])
def git_source(workdir):
    try:
        return {'top': subprocess.check_output(['git','-C',str(workdir),'rev-parse','--show-toplevel'], text=True).strip(), 'head': subprocess.check_output(['git','-C',str(workdir),'rev-parse','HEAD'], text=True).strip(), 'dirty': bool(subprocess.check_output(['git','-C',str(workdir),'status','--porcelain'], text=True).strip())}
    except Exception as ex: return {'error': str(ex)[:200]}
def tree_fingerprint(root):
    m = CORE.tree_manifest(root); return {'count': m['count'], 'bytes': m['bytes'], 'hash': m['sha256'], 'formula': 'sorted path + NUL + file_sha256 + newline, UTF-8'}
def manifest_formula_digest(manifest_file_or_obj):
    """Lead artifact_manifest formula: sha256('\n'.join(file_sha + '  ' + path))."""
    d = read_json(manifest_file_or_obj) if not isinstance(manifest_file_or_obj, dict) else manifest_file_or_obj
    files = sorted(d.get('files', []), key=lambda x: x['path'])
    return hashlib.sha256('\n'.join(x['sha256'] + '  ' + x['path'] for x in files).encode()).hexdigest()
def verify_manifest_tree(root, manifest_file):
    root = Path(root); man = read_json(manifest_file); files = {p.relative_to(root).as_posix(): sha256_file(p) for p in root.rglob('*') if p.is_file()}
    listed = {x['path']: x['sha256'] for x in man.get('files', [])}
    disk_only = sorted(set(files) - set(listed)); man_only = sorted(set(listed) - set(files)); diff = sorted(k for k in files if k in listed and files[k] != listed[k]); total = sum((root/k).stat().st_size for k in files)
    return {'root': str(root), 'manifestFile': str(manifest_file), 'manifestFileSha256': sha256_file(manifest_file), 'manifestDeclaredTreeSha256': man.get('sha256'), 'manifestCount': man.get('count'), 'manifestBytes': man.get('bytes'), 'diskCount': len(files), 'diskBytes': total, 'independentTreeSha256': tree_fingerprint(root)['hash'], 'manifestFormulaRecomputed': manifest_formula_digest(man), 'diskOnly': disk_only[:20], 'manifestOnly': man_only[:20], 'perFileMismatch': diff[:20], 'missing': len(disk_only), 'unexpected': len(man_only), 'mismatch': len(diff), 'perFileMatch': not disk_only and not man_only and not diff, 'countBytesMatch': man.get('count') == len(files) and man.get('bytes') == total}
def build_identity(ver, versions=None, out=None):
    versions = versions or load_versions(); v = version_entry(ver, versions); d = Path(v.get('distDir') or v.get('dist') or v['distDir'])
    mf = Path(v.get('manifestFile') or (MANIFEST / ('dist-%s.json' % ver)))
    audit = verify_manifest_tree(d, mf) if mf.exists() else {'error': 'manifest missing: %s' % mf, 'perFileMatch': False}
    ident = {'version': ver, 'sourceCommit': v.get('sourceCommit'), 'frontendCommit': v.get('frontendCommit', v.get('sourceCommit')), 'frontendTree': v.get('frontendTree', audit.get('independentTreeSha256')), 'distDir': str(d.resolve()), 'distTreeSha256': audit.get('independentTreeSha256'), 'manifestFile': str(mf), 'manifestFileSha256': audit.get('manifestFileSha256'), 'manifestDeclaredTreeSha256': audit.get('manifestDeclaredTreeSha256'), 'manifestFormulaRecomputed': audit.get('manifestFormulaRecomputed'), 'tauriExe': v.get('exe'), 'tauriExeSha256': sha256_file(v['exe']) if v.get('exe') else None, 'sidecar': v.get('sidecar'), 'sidecarSha256': sha256_file(v['sidecar']) if v.get('sidecar') else None, 'harnessSha256': sha256_file(HERE / 'phase3b_f_closeout.py'), 'datasetSha256': v.get('datasetSha256'), 'runtimeVersion': v.get('runtimeVersion', '0.3.8'), 'gitWorktree': v.get('worktree'), 'generatedAt': now_iso(), 'manifestAudit': {k: audit.get(k) for k in ('perFileMatch','countBytesMatch','diskCount','diskBytes','manifestCount','manifestBytes','diskOnly','manifestOnly','perFileMismatch','missing','unexpected','mismatch')}}
    if isinstance(v.get('identity'), dict): ident.update(v['identity'])
    if out: write_json(out, ident)
    return ident
def verify_ident(ident):
    """Recompute artifact hashes from disk and compare. Fail-closed."""
    errs = []
    d = Path(ident['distDir']); tf = tree_fingerprint(d)
    if ident.get('distTreeSha256') and ident['distTreeSha256'] != tf['hash']: errs.append('distTreeSha256 mismatch: disk %s declared %s' % (tf['hash'], ident['distTreeSha256']))
    for key, fkey in (('tauriExeSha256','tauriExe'), ('sidecarSha256','sidecar')):
        if ident.get(fkey):
            a = sha256_file(ident[fkey])
            if not a: errs.append('%s missing on disk: %s' % (fkey, ident[fkey]))
            elif ident.get(key) and a != ident[key]: errs.append('%s mismatch: disk %s declared %s' % (key, a, ident[key]))
    return {'ok': not errs, 'errors': errs, 'distTree': tf['hash'], 'distCount': tf['count'], 'distBytes': tf['bytes']}

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
def environment():
    gpu = []
    try:
        ps = subprocess.check_output(['powershell','-NoProfile','-Command',"Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,AdapterRAM | ConvertTo-Json -Compress"], text=True, timeout=25)
        g = json.loads(ps or '[]'); gpu = g if isinstance(g, list) else [g]
    except Exception as ex: gpu = [{'error': str(ex)[:200]}]
    webview = None
    try:
        import winreg
        for k in (r'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', r'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, k) as h: webview = winreg.QueryValueEx(h, 'pv')[0]
                if webview: break
            except OSError: pass
    except Exception: pass
    edge_exe = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'; edge_ver = None
    try:
        r = subprocess.run(['powershell','-NoProfile','-Command',"(Get-Item '%s').VersionInfo.ProductVersion" % edge_exe], capture_output=True, text=True, timeout=20); edge_ver = r.stdout.strip() or None
    except Exception: pass
    import importlib.metadata as md
    def ver(pkg):
        try: return md.version(pkg)
        except Exception: return None
    return {'capturedAt': now_iso(), 'platform': platform.platform(), 'python': sys.version, 'playwright': ver('playwright'), 'psutil': ver('psutil'), 'Pillow': ver('pillow'), 'node': (subprocess.run(['node','--version'], capture_output=True, text=True).stdout.strip() or None), 'edgeExe': edge_exe, 'edgeVersion': edge_ver, 'webView2RuntimeVersion': webview, 'gpu': gpu, 'cpuCount': os.cpu_count(), 'memTotalBytes': None, 'timeZone': time.strftime('%z'), 'screenCss': {'innerWidth': None, 'dpr': None}, 'notes': ['Probe Python 3.12.10 runs Playwright/psutil; backend uvicorn runs in qio backend venv Python 3.11.16', 'Headless Chromium/Edge numbers are NOT Windows Tauri Release/WebView2 numbers; desktop numbers kept separately']}

# ---------------------------------------------------------------------------
# DOM / view helpers (pure JS evaluate, no locator/ElementHandle retention)
# ---------------------------------------------------------------------------
def js_eval(page, js, arg=None): return page.evaluate(js) if arg is None else page.evaluate(js, arg)
def viewport_rect(page):
    return js_eval(page, "()=>{const vp=document.querySelector('.board-viewport'); if(!vp)return null; const r=vp.getBoundingClientRect(); return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height,x:r.x,y:r.y};}")
def surface_info(page):
    return js_eval(page, "()=>{const s=document.querySelector('.board-surface'); const vp=document.querySelector('.board-viewport'); if(!s||!vp)return null; const sr=s.getBoundingClientRect(), vr=vp.getBoundingClientRect(); return {surface:{x:sr.x,y:sr.y,w:sr.width,h:sr.height},viewport:{x:vr.x,y:vr.y,w:vr.width,h:vr.height,left:vr.left,top:vr.top,right:vr.right,bottom:vr.bottom},transform:getComputedStyle(s).transform,dialogs:[...document.querySelectorAll('[role=dialog]')].map(d=>d.getAttribute('aria-label')||d.className.slice(0,60)).slice(0,6),cards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length,groups:document.querySelectorAll('[data-im=\"group\"][data-group-id]').length,canvas:document.querySelectorAll('canvas[data-im=\"board-lite-canvas\"]').length};}")
def board_view(page):
    """Measured source of truth: .board-viewport rect + actual computed .board-surface transform -> world view in INCLUDED viewport."""
    s = surface_info(page)
    if not s: raise RuntimeError('board viewport/surface not mounted')
    tr = CORE.parse_transform(s['transform']); vp = s['viewport']
    wv = CORE.world_view(vp['w'], vp['h'], tr)
    # world coordinates of viewport-relative origin: CSS transform maps surface-local (x,y) -> (tx + s*x, ty + s*y) inside vp
    wv.update({'tx': tr['tx'], 'ty': tr['ty'], 'surfaceTransform': s['transform'], 'viewportCss': vp, 'surfaceCss': s['surface']})
    return wv
def card_client_point(card, wv):
    """§11.1 unified coordinate formula, using INCLUDED board viewport rect; raw world card + measured view."""
    vp = wv['viewportCss']; s = float(wv['scale']);
    clientX = vp['left'] + wv['tx'] + (float(card['x']) + float(card['w']) * 0.5) * s
    clientY = vp['top'] + wv['ty'] + (float(card['y']) + float(card['h']) * 0.5) * s
    return {'clientX': clientX, 'clientY': clientY}
def world_to_client(wx, wy, wv):
    vp = wv['viewportCss']; s = float(wv['scale']); return {'clientX': vp['left'] + wv['tx'] + wx * s, 'clientY': vp['top'] + wv['ty'] + wy * s}
def occluders(page):
    """Static interactive overlay rectangles that can intercept a pointer (toolbar, cards toolbars, dialogs, chrome)."""
    return js_eval(page, """()=>{const sels=['[data-im=\"board-toolbar\"]','[data-iw-chrome-tools]','.window-chrome','.chrome-bar','[data-im=\"card-toolbar\"]','[data-im=\"card-toolbar-host\"]','[role=\"dialog\"]','[data-im=\"group-tools\"]','#qio-interactive-chrome-extra']; const out=[]; for(const sel of sels){for(const e of document.querySelectorAll(sel)){const r=e.getBoundingClientRect(); if(r.width<=0||r.height<=0)continue; const cs=getComputedStyle(e); if(cs.visibility==='hidden'||cs.display==='none'||cs.pointerEvents==='none')continue; out.push({sel,x:r.x,y:r.y,w:r.width,h:r.height});}} return out;}""")
def safe_point_info(page, x, y, *, inside_viewport=True, occl=None):
    """Hit-test and classify the real element at client (x,y). Uses document.elementFromPoint only (read-only)."""
    return js_eval(page, """(a)=>{const x=a.x,y=a.y; const vp=document.querySelector('.board-viewport'); if(!vp)return {x,y,ok:false,reason:'no-viewport'}; const vr=vp.getBoundingClientRect(); if(x<vr.left+2||x>vr.right-2||y<vr.top+2||y>vr.bottom-2)return {x,y,ok:false,reason:'outside-viewport'}; const e=document.elementFromPoint(x,y); if(!e)return {x,y,ok:false,reason:'no-element'}; const info={x,y,ok:true,reason:null,el:{tag:e.tagName,cls:String(e.className&&e.className.baseVal!==undefined?e.className.baseVal:e.className||'').slice(0,100),im:e.getAttribute&&e.getAttribute('data-im'),cid:e.getAttribute&&e.getAttribute('data-card-id'),gid:e.getAttribute&&e.getAttribute('data-group-id')}}; const card=e.closest&&e.closest('[data-im=\"card\"][data-card-id]'); if(card){info.el.cardId=card.getAttribute('data-card-id'); const r=card.getBoundingClientRect(); info.el.cardRect={x:r.x,y:r.y,w:r.width,h:r.height}; info.el.cardCenter={x:r.x+r.width/2,y:r.y+r.height/2};} const g=e.closest&&e.closest('[data-im=\"group\"]'); if(g){info.el.groupId=g.getAttribute('data-group-id');} const toolbar=e.closest&&e.closest('[data-im=\"board-toolbar\"],[data-im=\"card-toolbar\"],[data-im=\"card-toolbar-host\"],[role=\"dialog\"],[data-iw-chrome-tools],.window-chrome'); if(toolbar)info.el.occluder=String(toolbar.getAttribute('data-im')||toolbar.className||toolbar.tagName).slice(0,60); return info;}""", {'x':x,'y':y})
def scan_blank_point(page):
    """Find a real blank board spot inside measured viewport that hits the viewport/surface, as far from edges/overlays as feasible. No synthetic events: returns client coords only."""
    return js_eval(page, """()=>{const vp=document.querySelector('.board-viewport'); const vr=vp.getBoundingClientRect(); const sels='[data-im=\\"card\\"],[data-im=\\"group\\"],[data-im=\\"card-toolbar\\"],[data-im=\\"board-toolbar\\"],[data-im=\\"card-toolbar-host\\"],[data-im=\\"card-toolbar\\"],[role=\\"dialog\\"],[data-im=\\"board-toolbar\\"],[data-iw-chrome-tools],.window-chrome,.ic-dock,.input-pill'; const safeL=vr.left+18,safeT=vr.top+18,safeR=vr.right-18,safeB=vr.bottom-18; let best=null; const margin=30; for(let y=safeT+margin;y<safeB-margin;y+=12){for(let x=safeL+margin;x<safeR-margin;x+=14){const e=document.elementFromPoint(x,y); if(!e)continue; if(e.closest(sels))continue; if(e.closest('button,input,textarea,select,a,[contenteditable=\\"true\\"]'))continue; const cls=String(e.className||''); const ok=e===vp||cls.includes('board-viewport')||cls.includes('board-surface')||cls.includes('board-canvas')||cls.includes('board-link-layer')||cls.includes('board-lite-layer'); if(!ok)continue; const d=Math.min(x-safeL,y-safeT,safeR-x,safeB-y); if(!best||d>best.d)best={x,y,d,tag:e.tagName,cls:cls.slice(0,80),hitClass:cls}; }} if(!best)return {ok:false,reason:'no-blank-point'}; return Object.assign({ok:true},best);}""")
def find_safe_card_point(page, candidate_ids=None, prefer='largest', avoid=None):
    """Scan real DOM full cards via elementFromPoint; return a candidate point on a card not covered by overlays/controls.
    Uses raw dataset coordinates only through DOM rects + measured view; never calls production picker. 'liteOnly' when only Canvas cards exist."""
    return js_eval(page, r"""(a)=>{
      const cards=[...document.querySelectorAll('[data-im="card"][data-card-id]')];
      const liteCanvas=document.querySelector('canvas[data-im="board-lite-canvas"]');
      if(!cards.length){ return liteCanvas ? {found:false,liteOnly:true,canvasHit:getComputedStyle(liteCanvas).pointerEvents} : {found:false,domCards:0,reason:'no-card-elements'}; }
      const vr=document.querySelector('.board-viewport').getBoundingClientRect();
      const skipSel='button,input,textarea,select,a,[contenteditable="true"],.card-toolbar,[data-im="card-toolbar"],[data-im="card-toolbar-host"],[data-im="card-icon-tools"],[data-im="card-fold"],[data-im="card-icon-edit"],[data-im="card-icon-copy"],[data-im="card-icon-hide"],[data-im="card-icon-bookmark"],[data-im="card-icon-delete"],[data-im="card-unfold"],[data-im="group-drag-handle"],[data-im="group-head"]';
      const fractions=[[0.5,0.5],[0.38,0.5],[0.62,0.5],[0.5,0.38],[0.5,0.62],[0.25,0.5],[0.75,0.5],[0.5,0.25],[0.5,0.75],[0.38,0.38],[0.62,0.62]];
      const out=[]; const want=a.ids && a.ids.length ? new Set(a.ids) : null;
      for(const card of cards){
        const id=card.getAttribute('data-card-id'); if(want && !want.has(id)) continue;
        const r=card.getBoundingClientRect(); if(r.width<8||r.height<8) continue;
        let chosen=null;
        for(const u of fractions){ const x=r.left+r.width*u[0], y=r.top+r.height*u[1]; if(x<vr.left+8||x>vr.right-8||y<vr.top+8||y>vr.bottom-8) continue;
          const e=document.elementFromPoint(x,y); if(!e) continue;
          const own=e.closest('[data-im="card"][data-card-id]'); if(!own||own.getAttribute('data-card-id')!==id) continue;
          if(e.closest('.window-chrome')||e.closest('[role="dialog"]')||e.closest('[data-im="board-toolbar"]')||e.closest('[data-iw-chrome-tools]')) continue;
          if(e.closest(skipSel)) continue;
          chosen={x,y,eim:e.getAttribute&&e.getAttribute('data-im'),etag:e.tagName,cls:String(e.className||'').slice(0,80)}; break; }
        if(!chosen) continue;
        out.push({id,rect:{x:r.x,y:r.y,w:r.width,h:r.height},point:chosen,area:r.width*r.height,fullyInside:r.left>=vr.left-1&&r.right<=vr.right+1&&r.top>=vr.top-1&&r.bottom<=vr.bottom+1});
      }
      if(!out.length) return {found:false,domCards:cards.length,reason:'no-unoccluded-card-point'};
      out.sort((a,b)=> a.prefer==='first'? a.id.localeCompare(b.id) : (a.area-b.area));
      const pick=out[0]; pick.found=true; pick.domCards=cards.length; pick.candidates=out.length; pick.liteCanvasExists=!!liteCanvas; return pick;
    }""", {'ids': list(candidate_ids) if candidate_ids else None, 'prefer': prefer})
def find_safe_group_point(page, target_group_id=None):
    """Find a real pointer target on a group frame's drag handle/head. Hit-test via elementFromPoint; must belong to same group."""
    return js_eval(page, r"""(a)=>{
      const groups=[...document.querySelectorAll('[data-im="group"][data-group-id]')]; if(!groups.length) return {found:false,reason:'no-group-elements'};
      const vr=document.querySelector('.board-viewport').getBoundingClientRect(); const out=[];
      for(const g of groups){ const gid=g.getAttribute('data-group-id'); if(a.gid && gid!==a.gid) continue; const gr=g.getBoundingClientRect();
        const handles=[...g.querySelectorAll('[data-im="group-drag-handle"],[data-im="group-head"],[data-im="group-name"]')];
        for(const h of handles){ const r=h.getBoundingClientRect(); if(r.width<4||r.height<4) continue; let x=r.left+r.width/2,y=r.top+r.height/2; if(x<vr.left+8||x>vr.right-8||y<vr.top+8||y>vr.bottom-8) continue; const e=document.elementFromPoint(x,y); if(!e) continue; const own=e.closest('[data-im="group"][data-group-id]'); if(!own||own.getAttribute('data-group-id')!==gid) continue; if(e.closest('.window-chrome,[role="dialog"],[data-im="board-toolbar"],[data-iw-chrome-tools],button,input,textarea,select,a')) continue; const hitHandle=e.closest('[data-im="group-drag-handle"]'); if(!hitHandle) continue; const hr=hitHandle.getBoundingClientRect(); x=hr.left+Math.min(hr.width*0.5,Math.max(12,hr.width/2)); y=hr.top+hr.height/2; const e2=document.elementFromPoint(x,y); const own2=e2&&e2.closest('[data-im="group"][data-group-id]'); if(!own2||own2.getAttribute('data-group-id')!==gid) continue; if(e2.closest('button,input,textarea,select,a,[role="dialog"],.window-chrome,[data-im="board-toolbar"],[data-iw-chrome-tools]')) continue; out.push({gid,id:gid,point:{x,y},hit:{etag:e2.tagName,eim:e2.getAttribute('data-im'),cls:String(e2.className||'').slice(0,70)},handle:hitHandle.getAttribute('data-im'),groupRect:{x:gr.x,y:gr.y,w:gr.width,h:gr.height},area:gr.width*gr.height}); break; } }
      if(!out.length) return {found:false,groups:groups.length,reason:'no-safe-group-handle'}; out.sort((a,b)=>b.area-a.area); const pick=out[0]; pick.found=true; pick.candidates=out.length; return pick;
    }""", {'gid': target_group_id})
def find_lite_canvas_point(page, card, wv):
    """Low-zoom Canvas mode: compute raw card projected point via world transform, then hit-test; Canvas must receive it (lite layer pointer-events auto)."""
    return scan_card_on_canvas_point(page, card, wv)

def scan_card_on_canvas_point(page, card, wv, avoid_occl=None):
    """For low-zoom lite Canvas mode: test points along the raw card's projected rect via real hit-testing.
    If the Canvas receives the point (pointer-events auto), returns client coords + hit element; does NOT call production picker."""
    rect = {'left': wv['viewportCss']['left'] + wv['tx'] + float(card['x']) * wv['scale'], 'top': wv['viewportCss']['top'] + wv['ty'] + float(card['y']) * wv['scale'], 'width': float(card['w']) * wv['scale'], 'height': float(card['h']) * wv['scale']}
    pts = [{'u':0.5,'v':0.5},{'u':0.5,'v':0.55},{'u':0.4,'v':0.5},{'u':0.6,'v':0.5},{'u':0.5,'v':0.4},{'u':0.5,'v':0.6},{'u':0.3,'v':0.5},{'u':0.7,'v':0.5},{'u':0.5,'v':0.3},{'u':0.5,'v':0.7}]
    vp = wv['viewportCss']
    for p in pts:
        x = rect['left'] + rect['width'] * p['u']; y = rect['top'] + rect['height'] * p['v']
        if not (vp['left']+8 <= x <= vp['right']-8 and vp['top']+8 <= y <= vp['bottom']-8): continue
        h = safe_point_info(page, x, y)
        if not h.get('ok'): continue
        oc = h['el'].get('occluder')
        if oc: continue
        im = h['el'].get('im'); tag = h['el']['tag']; cls = h['el'].get('cls','')
        if im == 'card' or 'card' in cls.lower(): continue  # want the canvas, not a full DOM card or its child (avoid the overlaid full card)
        if tag == 'CANVAS' or im == 'board-lite-canvas':
            return {'ok': True, 'clientX': x, 'clientY': y, 'rect': rect, 'hit': h, 'pointInsideCard': True}
    return {'ok': False, 'reason': 'canvas not hit at card-projected points', 'rect': rect}

# ---------------------------------------------------------------------------
# Frame-timing watcher (rAF + long tasks + Performance metrics deltas)
# ---------------------------------------------------------------------------
FRAMES_JS = """(opts)=>{const t=[]; const lt=[]; const start=performance.now(); window.__fW={t,lt,active:true,start}; window.__fW.raf=(ts)=>{if(!window.__fW.active)return; t.push(performance.now()); window.__fW.rafId=requestAnimationFrame(window.__fW.raf)}; window.__fW.rafId=requestAnimationFrame(window.__fW.raf); try{const po=new PerformanceObserver((list)=>{for(const e of list.getEntries())lt.push({start:e.startTime,duration:e.duration})}); po.observe({type:'longtask',buffered:false}); window.__fW.po=po;}catch(e){} return start;}"""
def frames_begin(page): return js_eval(page, FRAMES_JS)
def frames_collect(page, *, stop=True):
    raw = js_eval(page, """(stop)=>{const w=window.__fW; if(!w)return {error:'no-watcher'}; const t=w.t.slice(); if(stop){w.active=false; try{w.po&&w.po.disconnect();}catch(e){} try{cancelAnimationFrame(w.rafId);}catch(e){}} const d=[]; for(let i=1;i<t.length;i++)d.push(t[i]-t[i-1]); const lts=(w.lt||[]).map(x=>({start:x.start,duration:x.duration})); return {start:w.start,timeline:t,intervals:d,longTasks:lts};}""", stop)
    d = [float(x) for x in raw.get('intervals', []) if x is not None and math.isfinite(x)]; lts = raw.get('longTasks', [])
    pct = lambda p: CORE.percentile(d, p) if d else None
    return {'frames': len(d), 'maxFrameGapMs': max(d) if d else None, 'p50Ms': pct(0.5), 'p95Ms': pct(0.95), 'over33Ms': sum(1 for x in d if x > 100/3), 'over50Ms': sum(1 for x in d if x > 50), 'over100Ms': sum(1 for x in d if x > 100), 'longTaskCount': len(lts), 'longTaskTotalMs': sum(float(x.get('duration', 0)) for x in lts), 'longTasks': lts[:30], 'timeline': raw.get('timeline', [])[:4000], 'intervals': d[:4000]}
def perf_metrics_delta(bp):
    """Track incremental layout/style/paint counters using Performance.getMetrics (absolute counts; caller diffs)."""
    m = bp.metrics() if hasattr(bp, 'metrics') else {x['name']: x['value'] for x in cdp_session(bp).send('Performance.getMetrics')['metrics']}; keys = ('LayoutCount','RecalcStyleCount','LayoutDuration','RecalcStyleDuration','ScriptDuration','TaskDuration','JSHeapUsedSize','Nodes','JSEventListeners','Documents')
    return {k: float(m.get(k) or 0) for k in keys if k in m}
_CDP_CACHE = {}
def cdp_session(page):
    k = id(page)
    if k not in _CDP_CACHE or not _CDP_CACHE[k].get('alive', True):
        try:
            s = page.context.new_cdp_session(page); s.send('Performance.enable'); _CDP_CACHE[k] = {'s': s, 'alive': True}
        except Exception:
            _CDP_CACHE[k] = {'s': None, 'alive': False}; raise
    return _CDP_CACHE[k]['s']
def diff_metrics(a, b):
    out = {}
    for k in b:
        if k in a:
            d = b[k] - a[k]; out[k] = round(d * 1000, 4) if k.endswith('Duration') else d
    if 'RecalcStyleDuration' in out: out['RecalcStyleDurationMs'] = out['RecalcStyleDuration']
    if 'LayoutDuration' in out: out['LayoutDurationMs'] = out['LayoutDuration']
    if 'ScriptDuration' in out: out['ScriptDurationMs'] = out['ScriptDuration']
    if 'TaskDuration' in out: out['TaskDurationMs'] = out['TaskDuration']
    return out

# ---------------------------------------------------------------------------
# Real mouse actions with actual result verification
# ---------------------------------------------------------------------------
def _mouse_drag(page, x0, y0, path, *, hold_ms=20, move_gap_ms=16, trailing_ms=120):
    """Input trajectory preserved across versions. `path` is list of cumulative (dx,dy) pointer targets.
    Returns event timing from real DOM pointerdown/pointerup capture watchers and driver wall time. Timing excludes any screenshot/heap/assert work."""
    page.evaluate("""()=>{const w=window.__fAct={down:null,up:null,firstMove:null,downX:null,downY:null}; if(w.cleanup)w.cleanup(); const d=(e)=>{w.down=performance.now();w.downX=e.clientX;w.downY=e.clientY;}; const u=(e)=>{w.up=performance.now();w.upX=e.clientX;w.upY=e.clientY;}; w.cd=(e)=>{if(w.firstMove===null&&w.down!==null)w.firstMove=performance.now();}; document.addEventListener('pointerdown',d,{capture:true}); document.addEventListener('pointerup',u,{capture:true}); document.addEventListener('pointermove',w.cd,{capture:true}); w.cleanup=()=>{document.removeEventListener('pointerdown',d,true);document.removeEventListener('pointerup',u,true);document.removeEventListener('pointermove',w.cd,true); if(w.po){try{w.po.disconnect();}catch(e){}}}; try{w.po=new PerformanceObserver((l)=>{for(const e of l.getEntries())w.lt.push(e.duration)}); w.lt=[]; w.po.observe({type:'longtask',buffered:false});}catch(e){} }""")
    t0 = time.perf_counter(); frames_begin(page); page.mouse.move(x0, y0); page.wait_for_timeout(40); page.mouse.down(); page.wait_for_timeout(hold_ms)
    for dx, dy in path:
        page.mouse.move(x0 + dx, y0 + dy); page.wait_for_timeout(move_gap_ms)
    page.mouse.up(); page.wait_for_timeout(trailing_ms)
    wall = round((time.perf_counter() - t0) * 1000, 3)
    fr = frames_collect(page); fr.pop('timeline', None); fr.pop('intervals', None)
    act = page.evaluate("""()=>{const w=window.__fAct; try{if(w.po)w.po.disconnect();}catch(e){} return {down:w.down,up:w.up,firstMove:w.firstMove,longTasks:w.lt||[],downX:w.downX,downY:w.downY,upX:w.upX,upY:w.upY};}""")
    down, up = act.get('down'), act.get('up')
    return {'driverWallMs': wall, 'eventMs': round(up - down, 3) if down is not None and up is not None else None, 'inputPath': path, 'holdMs': hold_ms, 'moveGapMs': move_gap_ms, 'trailingWaitMs': trailing_ms, 'pointerDownSeen': down is not None, 'pointerUpSeen': up is not None, 'frames': fr, 'driverLongTasksMs': round(sum(float(x) for x in act.get('longTasks', [])), 3), 'inputStartMillis': t0 * 1000.0, 'rafFirstAfterInputMs': (fr.get('p50Ms') or 0), 'act': {k: act.get(k) for k in ('down','up','firstMove')}}

def capture_formal(page, ids=None):
    """Read formal state snapshot after timing: transform + DOM rects for named cards + annotations. No screenshots/heap/logs inside timed region."""
    return js_eval(page, """(ids)=>{const s=document.querySelector('.board-surface'); const get=(id)=>{const e=document.querySelector('[data-im=\"card\"][data-card-id=\"'+id+'\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};}; const tr=s?getComputedStyle(s).transform:null; const out={transform:tr,rects:{}}; if(ids){for(const id of ids)out.rects[id]=get(id);} return out;}""", ids or [])
def measure_drag(page, *, kind, expected, wv=None, target=None, path=None, pointer=None, verify=None):
    """`kind` in ('dragCard','dragGroup','pan'). For dragCard/dragGroup `target` is a {clientX,clientY,id} from safe scanning; pan uses pointer.
    `verify` must provide expected-state checks from real data: {'successor':fn or IDs check via closure}. Returns detailed validated record."""
    wv0 = wv or board_view(page)
    if kind in ('dragCard', 'dragGroup'):
        if not target: raise RuntimeError('no safe target for %s' % kind)
        x, y, tid = target['clientX'], target['clientY'], target.get('id') or target.get('groupId')
        path = path or [(-6*i, -4*i) for i in range(1, 11)]
        before = capture_formal(page, [tid] if kind == 'dragCard' else [])
        m_before = perf_metrics_delta(None) if False else None
        m0 = perf_metrics_delta(page)
        res = _mouse_drag(page, x, y, path)
        m1 = perf_metrics_delta(page)
        after = capture_formal(page, [tid] if kind == 'dragCard' else [])
        dx_expected = path[-1][0]; dy_expected = path[-1][1]
        out = {'kind': kind, 'target': {'id': tid, 'clientX': x, 'clientY': y, 'hit': target.get('hit') or target.get('point')}, **res}
        if kind == 'dragCard':
            rb, ra = before['rects'].get(tid), after['rects'].get(tid)
            out['cardRectBefore'] = rb; out['cardRectAfter'] = ra; out['domDelta'] = {'dx': round(ra['x'] - rb['x'], 3), 'dy': round(ra['y'] - rb['y'], 3)} if rb and ra else None
            # CSS viewport scroll is unchanged (headless 1660x1060 no scroll in board); expected delta is pointer path * scale, up to zoom/constraints
            out['expectedPointerDelta'] = {'dx': dx_expected, 'dy': dy_expected}
            # Real target moved in the expected direction by a substantial fraction of the pointer path (allows scale factor <1: movement in world units)
            out['cardMoved'] = bool(rb and ra and (abs(ra['x'] - rb['x']) > 1.0 or abs(ra['y'] - rb['y']) > 1.0))
            out['cardMovedDirectionOk'] = bool(rb and ra and (ra['x'] - rb['x']) * dx_expected > 0 and (ra['y'] - rb['y']) * dy_expected > 0)
            out['transformBefore'] = before['transform']; out['transformAfter'] = after['transform']
            out['panUnchanged'] = bool(before['transform'] == after['transform'])
            if verify: out['businessVerification'] = verify(out)
            valid = out['pointerDownSeen'] and out['pointerUpSeen'] and res['eventMs'] is not None and out['cardMoved'] and out['cardMovedDirectionOk'] and out['transformBefore'] == out['transformAfter']
            if verify: valid = valid and bool(out.get('businessVerification', {}).get('ok'))
            out['valid'] = bool(valid)
        out['perfDelta'] = diff_metrics(m0, m1)
        return out
    raise ValueError('use measure_pan for pan')
def measure_pan(page, *, pointer=None, path=None, wv=None):
    wv0 = wv or board_view(page)
    if pointer is None: pointer = scan_blank_point(page)
    if not pointer.get('ok'): raise RuntimeError('no safe blank pan point: %r' % pointer)
    x, y = pointer['x'], pointer['y']; path = path or [(11.25*i, 6.875*i) for i in range(1, 9)]
    before = surface_info(page); m0 = perf_metrics_delta(page); res = _mouse_drag(page, x, y, path); m1 = perf_metrics_delta(page); after = surface_info(page)
    wv0 = board_view(page) if False else wv0
    # measure via transform delta before/after (resolve final view)
    tr0 = CORE.parse_transform(before['transform']); tr1 = CORE.parse_transform(after['transform'])
    dt = {'dx': round(tr1['tx'] - tr0['tx'], 3), 'dy': round(tr1['ty'] - tr0['ty'], 3)}; ds = tr1['scale'] - tr0['scale']
    pdx, pdy = path[-1]
    out = {'kind': 'pan', 'target': {'clientX': x, 'clientY': y, 'hit': pointer.get('tag'), 'cls': pointer.get('cls')}, **res, 'transformBefore': before['transform'], 'transformAfter': after['transform'], 'viewportDelta': dt, 'scaleDelta': round(ds, 6), 'panMoved': (abs(dt['dx']) > 1.0 or abs(dt['dy']) > 1.0), 'panDirectionOk': (dt['dx'] * pdx > 0 and dt['dy'] * pdy > 0), 'scaleUnchanged': abs(ds) < 1e-6, 'perfDelta': diff_metrics(m0, m1), 'expectedPointerDelta': {'dx': pdx, 'dy': pdy}}
    out['valid'] = bool(out['pointerDownSeen'] and out['pointerUpSeen'] and res['eventMs'] is not None and out['panMoved'] and out['panDirectionOk'] and out['scaleUnchanged'])
    return out
def measure_zoom(page, *, pointer=None, wheel_steps=None, wv=None):
    wv0 = wv or board_view(page)
    if pointer is None: pointer = scan_blank_point(page)
    if not pointer.get('ok'): raise RuntimeError('no safe blank zoom point: %r' % pointer)
    x, y = pointer['x'], pointer['y']; wheel_steps = wheel_steps or [(-120,)] * 6
    before = surface_info(page); m0 = perf_metrics_delta(page); frames_begin(page)
    t0 = time.perf_counter(); page.mouse.move(x, y); page.wait_for_timeout(60)
    events = []
    for k, step in enumerate(wheel_steps):
        dy = step[0] if isinstance(step, (tuple, list)) else step; page.mouse.wheel(0, dy); page.wait_for_timeout(30); events.append(dy)
    page.wait_for_timeout(120); wall = round((time.perf_counter() - t0) * 1000, 3); fr = frames_collect(page); fr.pop('timeline', None); fr.pop('intervals', None); m1 = perf_metrics_delta(page); after = surface_info(page)
    tr0 = CORE.parse_transform(before['transform']); tr1 = CORE.parse_transform(after['transform']); ds = tr1['scale'] - tr0['scale']; net = sum(events)
    out = {'kind': 'zoom', 'target': {'clientX': x, 'clientY': y, 'hit': pointer.get('tag'), 'cls': pointer.get('cls')}, 'driverWallMs': wall, 'eventMs': None, 'inputKind': 'mouse.wheel', 'wheelSteps': events, 'wheelDeltasTotal': net, 'holdMs': None, 'moveGapMs': None, 'frames': fr, 'transformBefore': before['transform'], 'transformAfter': after['transform'], 'scaleBefore': tr0['scale'], 'scaleAfter': tr1['scale'], 'scaleDelta': round(ds, 6), 'zoomMoved': abs(ds) > 0.005, 'zoomDirectionOk': (ds > 0 if net < 0 else ds < 0), 'perfDelta': diff_metrics(m0, m1)}
    out['valid'] = bool(out['zoomMoved'] and out['zoomDirectionOk'] and fr.get('frames', 0) > 0 and wall > 0)
    return out
def measure_view_all(page, *, expect_all=None, wv=None):
    """Click real view-all button via real mouse at measured coordinates. Validates viewport scale change; with expect_all dataset+measured view validates legal objects enter view."""
    pt = js_eval(page, """()=>{const e=document.querySelector('[data-im=\"view-all\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2,aria:e.getAttribute('aria-label')};}""")
    if not pt: return {'kind': 'viewAll', 'valid': False, 'error': 'view-all button missing'}
    hit = safe_point_info(page, pt['x'], pt['y']); before = surface_info(page); m0 = perf_metrics_delta(page); frames_begin(page)
    t0 = time.perf_counter(); page.mouse.move(pt['x'], pt['y']); page.mouse.click(pt['x'], pt['y']); page.wait_for_timeout(450); wall = round((time.perf_counter() - t0) * 1000, 3); fr = frames_collect(page); fr.pop('timeline', None); fr.pop('intervals', None); m1 = perf_metrics_delta(page); after = surface_info(page)
    tr0 = CORE.parse_transform(before['transform']); tr1 = CORE.parse_transform(after['transform'])
    out = {'kind': 'viewAll', 'target': {'clientX': pt['x'], 'clientY': pt['y'], 'hit': hit.get('el')}, 'driverWallMs': wall, 'eventMs': None, 'inputKind': 'mouse.click', 'frames': fr, 'transformBefore': before['transform'], 'transformAfter': after['transform'], 'scaleBefore': tr0['scale'], 'scaleAfter': tr1['scale'], 'valid': bool(abs(tr1['scale'] - tr0['scale']) > 0.005 and fr.get('frames', 0) > 0 and wall > 0), 'perfDelta': diff_metrics(m0, m1)}
    if expect_all is not None:
        wv1 = CORE.world_view(after['viewport']['w'], after['viewport']['h'], after['transform']); vis = CORE.expected_visible_ids(expect_all.get('cards', []), wv1)
        out['expectedVisibleAfter'] = len(vis); out['allLegalObjectsVisible'] = len(vis) == len(expect_all.get('cards', [])); out['visibleIdsAfterSample'] = vis[:8]; out['valid'] = bool(out['valid'] and len(vis) >= len(expect_all.get('cards', [])) - 0)
    return out
def measure_view_all_restore(page, *, target_point=None, target_path=None, wv=None):
    """Pending partner helper; implemented in threshold module (uses real wheel / pan to restore local view)."""
    raise NotImplementedError
def surface_after(page): return board_view(page)

# ---------------------------------------------------------------------------
# Dynamic-port production browser page (no production edits, no hardcoded 8734 reliance)
# ---------------------------------------------------------------------------
def closeout_page(pw, dist, url, token, backend_port, viewport=(1656, 1026), dpr=1, headless=True, view=None, board_id='board_default', extra_init=()):
    """Production dist served unmodified; frontend's default http://127.0.0.1:8734 requests are transparently routed to the isolated backend_port.
    Observer JS same-origin check uses window.__fBackendPort. Token sent as Bearer and via observer fetch wrapper. No production code changed."""
    import re as _re, json as _json
    bp = object.__new__(B.ServedProduction)
    bp.browser = pw.chromium.launch(executable_path=R.EDGE, headless=headless, args=['--disable-dev-shm-usage','--no-first-run'])
    bp.context = bp.browser.new_context(viewport={'width': viewport[0], 'height': viewport[1]}, device_scale_factor=dpr, service_workers='block')
    bp.external = []; bp.rerouted = []
    def block(route):
        u = route.request.url
        if u == url or u.startswith(url + '/') or u.startswith(url + '?') or u.startswith(url + '#'):
            route.continue_(); return
        if _re.match(r'^http://127\.0\.0\.1:8734(/|$)', u):
            new = u.replace('http://127.0.0.1:8734', 'http://127.0.0.1:%d' % int(backend_port), 1); bp.rerouted.append(u[:240]); route.continue_(url=new); return
        bp.external.append(u[:300]); route.abort()
    bp.context.route(_re.compile(r'^https?://'), block)
    bp.page = bp.context.new_page(); bp.page_errors = []; bp.console = []; bp.failed = []; bp.requests = []
    bp.page.on('pageerror', lambda e: bp.page_errors.append(str(e)[:500]))
    bp.page.on('console', lambda m: bp.console.append({'type': m.type, 'text': m.text[:350]}) if m.type == 'error' else None)
    bp.page.on('requestfailed', lambda r: bp.failed.append({'url': r.url[:280], 'error': str(r.failure)[:180]}))
    bp.page.on('request', lambda r: bp.requests.append({'url': r.url[:280], 'method': r.method, 'resource': r.resource_type}))
    obs = (HERE / 'phase3b_f_observer_init.js').read_text(encoding='utf-8').replace('"__TOKEN__"', _json.dumps(token))
    bp.page.add_init_script('window.__fBackendPort = %d;' % int(backend_port))
    # Observer fetch wrapper attaches Auth only when same host+port matches 8734; route.continue_ sends rewritten port so attach Bearer for our dynamic backend too.
    obs2 = obs.replace("const same = u.hostname === '127.0.0.1' && u.port === '8734';", "const same = u.hostname === '127.0.0.1' && (u.port === '8734' || u.port === String(window.__fBackendPort || 8734) || u.port === '');")
    bp.page.add_init_script(obs2)
    # also force authorization header for our backend port in fetch (observer wrapper already sets Bearer token)
    if view is not None:
        for key_bid in dict.fromkeys([board_id, 'board_default']):
            bp.page.add_init_script("try { localStorage.setItem('qio-board-view:' + %s, %s); localStorage.setItem('qio-board-hint-seen', '1'); } catch(e) {}" % (_json.dumps(key_bid), _json.dumps(_json.dumps(view))))
    for js in extra_init: bp.page.add_init_script(js)
    bp.url = url; bp.page.goto(url + '/#/interactive', wait_until='load', timeout=30000)
    try:
        bp.page.wait_for_function('()=>!!document.querySelector(\'[data-im="interactive-stage"]\') || !!document.querySelector(\'[role="dialog"]\')', timeout=30000)
    except Exception:
        dbg = {'url': bp.page.url, 'text': bp.page.inner_text('body')[:1000], 'errors': bp.page_errors, 'console': bp.console[-20:], 'failed': bp.failed, 'external': bp.external, 'reroutedLast': bp.rerouted[-10:]}
        try: bp.page.screenshot(path=str(R.EVIDENCE / 'runtime' / 'browser-load-failed.png'))
        except Exception: pass
        raise RuntimeError('browser stage wait: ' + _json.dumps(dbg, ensure_ascii=False)[:2600])
    try:
        bp.page.wait_for_function('()=>window.__fTransport !== undefined && window.__fCanvas !== undefined', timeout=4000)
    except Exception as ex:
        raise RuntimeError('observer transport not installed before app boot: %r; errors=%r' % (str(ex)[:140], bp.page_errors[:4]))
    bp.cdp = bp.context.new_cdp_session(bp.page); bp.cdp.send('Performance.enable')
    return bp

def open_closeout_sample(pw, dist, url, token, backend_port, bid, view, viewport=(1656, 1026)):
    bp = closeout_page(pw, dist, url, token, backend_port, viewport=viewport, view=view, board_id=bid)
    B.wait_board(bp.page, 30000)
    B.wait_until(lambda: F.topic_state_id(bp) == bid, timeout=12000)
    bp.page.wait_for_timeout(350)
    last = None; stable = 0; deadline = time.time() + 8
    while time.time() < deadline:
        st = bp.page.evaluate("()=>{const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); return {cards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length, lite:c?Number(c.dataset.liCardCount||0):0};}")
        key = (st['cards'], st['lite'])
        if key == last and (st['cards'] + st['lite']) > 0: stable += 1
        else: stable = 0
        if stable >= 3: break
        last = key; bp.page.wait_for_timeout(100)
    return bp

def port_available(port):
    import socket
    s = socket.socket(); s.settimeout(0.4)
    try:
        # connect_ex detects existing listener; bind check catches wildcard listeners
        if s.connect_ex(('127.0.0.1', int(port))) == 0: return False
    except Exception: pass
    finally:
        try: s.close()
        except Exception: pass
    s2 = socket.socket(); s2.settimeout(0.4)
    try:
        s2.bind(('127.0.0.1', int(port))); return True
    except Exception: return False
    finally:
        try: s2.close()
        except Exception: pass
def wait_port_free(port, timeout_s=180.0, poll=1.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        if port_available(port): return True, round(time.monotonic() - t0, 2)
        time.sleep(poll)
    return False, round(time.monotonic() - t0, 2)

