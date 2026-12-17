# -*- coding: utf-8 -*-
"""Agent F browser client for unmodified production + real backend.
Separate geometry, timing, heap, logs, and screenshots. Read-only observer JS lives beside this file.
R6 split input/render timing, lite-card client coordinates, mount split and drag business verification are in phase3b_f_contract.py / phase3b_f_measure.py (Agent D). Legacy openMs is not the board mount metric.
Headless Edge is not Windows Tauri Release; keep those separate.
"""
from __future__ import annotations
import os, sys, json, time, re, statistics, datetime, argparse, base64, hashlib, traceback
from pathlib import Path
import psutil
from playwright.sync_api import sync_playwright
import phase3b_f_runtime as R
import phase3b_f_core as CORE
import phase3b_f_fixtures as FX

HERE=Path(__file__).resolve().parent
def _j(name): return (HERE/name).read_text(encoding="utf-8")

class ServedProduction:
    def __init__(self,pw,dist,url,token,viewport=(1600,900),dpr=1,headless=True,view=None,board_id="board_default",backend_port=None):
        self.backend_port=int(backend_port) if backend_port is not None else R.backend_port()
        self.browser=pw.chromium.launch(executable_path=R.EDGE,headless=headless,args=["--disable-dev-shm-usage","--no-first-run"])
        try:
            self._init_after_launch(url, token, viewport, dpr, view, board_id)
        except Exception:
            self.close()
            raise

    def _init_after_launch(self, url, token, viewport, dpr, view, board_id):
        self.context=self.browser.new_context(viewport={"width":viewport[0],"height":viewport[1]},device_scale_factor=dpr,service_workers="block")
        self.external=[]
        def block(route):
            self.external.append(route.request.url[:300]); route.abort()
        self.context.route(re.compile(r"^https?://(?!127\.0\.0\.1(?::|/|$)|localhost(?::|/|$))"), block)
        self.page=self.context.new_page(); self.page_errors=[]; self.console=[]; self.failed=[]; self.requests=[]
        self.page.on("pageerror",lambda e:self.page_errors.append(str(e)[:500]))
        self.page.on("console",lambda m:self.console.append({"type":m.type,"text":m.text[:350]}) if m.type=="error" else None)
        self.page.on("requestfailed",lambda r:self.failed.append({"url":r.url[:280],"error":str(r.failure)[:180]}))
        self.page.on("request",lambda r:self.requests.append({"url":r.url[:280],"method":r.method,"resource":r.resource_type}))
        self.page.add_init_script("window.__fConfig = { backendPort: %s };" % json.dumps(str(self.backend_port)))
        # Init scripts execute in registration order. Observer auth wrapper MUST be installed first so it
        # wraps the original fetch. The port-redirect wrapper registered next becomes the outer fetch and
        # rewrites the dist's default 127.0.0.1:8734 boot/API calls to the exclusive backend; the observer
        # then sees that loopback request (its own port) and adds the bearer token. Registering these two
        # in the reverse order made observer reject the still-8734 boot /api/health as external (smoke stuck).
        self.page.add_init_script(_j("phase3b_f_observer_init.js").replace('"__TOKEN__"',json.dumps(token)))
        # Production dist defaults loopback API to 127.0.0.1:8734; redirect only that default to this run's exclusive backend port.
        self.page.add_init_script("""(() => { const cfg=window.__fConfig||{}; const port=String(cfg.backendPort||"8738"); const isDefault=(u)=> (u.hostname==="127.0.0.1"||u.hostname==="localhost") && u.port==="8734"; const orig=window.fetch.bind(window); window.fetch=async function(input,opts){ let u; try{u=new URL(typeof input==="string"?input:(input&&input.url)||String(input),location.href);}catch(e){return orig(input,opts);} if(isDefault(u)){ return orig("http://127.0.0.1:"+port+u.pathname+u.search, opts && Object.assign({},opts,{mode:"cors"})); } return orig(input,opts); }; const OrigES=window.EventSource; if(OrigES){ window.EventSource=class extends OrigES { constructor(url,o){ try{ const u=new URL(String(url),location.href); if(isDefault(u)) url="http://127.0.0.1:"+port+u.pathname+u.search; }catch(e){} super(url,o); } }; } })();""")
        if view is not None:
            for key_bid in dict.fromkeys([board_id, "board_default"]):
                self.page.add_init_script("try { localStorage.setItem('qio-board-view:' + %s, %s); localStorage.setItem('qio-board-hint-seen', '1'); } catch(e) {}" % (json.dumps(key_bid), json.dumps(json.dumps(view))))
        self.url=url; self.page.goto(url+"/#/interactive",wait_until="load",timeout=30000)
        try:
            self.page.wait_for_function("()=>!!document.querySelector('[data-im=\"interactive-stage\"]') || !!document.querySelector('[role=\"dialog\"]')",timeout=30000)
        except Exception:
            dbg={"url":self.page.url,"text":self.page.inner_text("body")[:1000],"errors":self.page_errors,"console":self.console[-20:],"failed":self.failed,"external":self.external,"requests":self.requests[-15:]}
            try: self.page.screenshot(path=str(R.EVIDENCE/"runtime"/"browser-load-failed.png"))
            except Exception: pass
            self.close()
            raise RuntimeError("browser stage wait: "+json.dumps(dbg,ensure_ascii=False)[:2600])
        try:
            self.page.wait_for_function("()=>window.__fTransport !== undefined && window.__fCanvas !== undefined",timeout=4000)
        except Exception as ex:
            raise RuntimeError("observer transport not installed before app boot: %r; errors=%r"% (str(ex)[:140],self.page_errors[:4]))
        self.cdp=self.context.new_cdp_session(self.page); self.cdp.send("Performance.enable")
    def close(self):
        try:self.context.close()
        except Exception:pass
        try:self.browser.close()
        except Exception:pass
    def metrics(self):
        ms=self.cdp.send("Performance.getMetrics")["metrics"]; return {x["name"]:x["value"] for x in ms}
    def heap(self):
        try:return self.cdp.send("Runtime.getHeapUsage")
        except Exception as ex:return {"error":str(ex)[:200]}
    def dom(self):
        try:return self.cdp.send("Memory.getDOMCounters")
        except Exception as ex:return {"error":str(ex)[:200]}
    def js(self):
        try:return self.cdp.send("Runtime.evaluate",{"expression":"JSON.stringify(window.__fLog || {})","returnByValue":True})["result"].get("value")
        except Exception as ex:return json.dumps({"error":str(ex)[:200]})
    def snapshot(self): return self.page.evaluate(_j("phase3b_f_observer_snapshot.js"))
    def canvas_sample(self): return self.page.evaluate(_j("phase3b_f_observer_sample.js"),{})
    def canvas_card_sample(self,cards,transform,viewport): return self.page.evaluate(_j("phase3b_f_observer_cards.js"),{"cards":cards,"transform":transform,"viewport":viewport})
    def screenshot(self,path=None):
        if path is None:
            path=R.EVIDENCE/"runtime"/"shots"/(datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".png")
        path=Path(path); path.parent.mkdir(parents=True,exist_ok=True); self.page.screenshot(path=str(path),full_page=False); return {"path":str(path),"bytes":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}
    def frames_start(self):
        return self.page.evaluate("""()=>{const t=[]; window.__fFrames={t,active:true}; window.__fFrames.raf=()=>{if(!window.__fFrames.active)return;t.push(performance.now());requestAnimationFrame(window.__fFrames.raf)}; window.__fFrames.first=performance.now(); requestAnimationFrame(window.__fFrames.raf); return window.__fFrames.first;}""")
    def frames_end(self,settle_ms=40):
        self.page.wait_for_timeout(settle_ms)
        return self.page.evaluate("""()=>{window.__fFrames.active=false; const t=window.__fFrames.t.slice(); const d=[]; for(let i=1;i<t.length;i++) d.push(t[i]-t[i-1]); const sd=d.slice().sort((a,b)=>a-b); const pct=(p)=>sd.length?sd[Math.min(sd.length-1,Math.floor((sd.length-1)*p))]:null; return {start:window.__fFrames.first, timeline:t, intervals:d, maxGap:d.length?Math.max(...d):null, over33:d.filter(x=>x>100/3).length, over50:d.filter(x=>x>50).length, over100:d.filter(x=>x>100).length, p50:pct(.5), p95:pct(.95), frames:d.length};}""")
    def canvas_capture(self,mode):
        return self.page.evaluate("""(mode)=>{const c=window.__fCanvas; if(mode==='reset'){c.operations=[];c.clears=0;c.paintSeq=0;c.active=true;} else if(mode==='stop'){c.active=false;} return {active:c.active, ops:c.operations.length, clears:c.clears};}""",mode)
    def canvas_take(self):
        return self.page.evaluate("""()=>{const c=window.__fCanvas; const byMethod={}; const byCanvas={}; for(const x of c.operations){byMethod[x.m]=(byMethod[x.m]||0)+1; const key=x.canvas||'(none)'; byCanvas[key]=byCanvas[key]||{ops:0,clears:0,seqs:new Set(),styles:{}}; const b=byCanvas[key]; b.ops++; if(x.m==='clearRect') b.clears++; b.seqs.add(x.seq); if(x.style){b.styles[x.style]=(b.styles[x.style]||0)+1;} } const out={ops:c.operations.length, clears:c.clears, paintSeq:c.paintSeq, byMethod, byCanvas:{}}; for(const k in byCanvas){out.byCanvas[k]={ops:byCanvas[k].ops, clears:byCanvas[k].clears, distinctPaintSeqs:byCanvas[k].seqs.size, styles:Object.entries(byCanvas[k].styles).sort((a,b)=>b[1]-a[1]).slice(0,20)};} return out;}""")

def wait_board(page, timeout=30000, allow_empty=False):
    deadline=time.time()+timeout/1000
    while time.time()<deadline:
        st=page.evaluate("()=>{const s=document.querySelector('.board-surface'); return {surface:!!s, cards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length, canvas:document.querySelectorAll('canvas[data-im=\"board-lite-canvas\"]').length, stage:!!document.querySelector('[data-im=\"interactive-stage\"]'), dialogs:[...document.querySelectorAll('[role=\"dialog\"]')].map(d=>d.getAttribute('aria-label')||d.className).slice(0,4), text:document.body.innerText.slice(0,150)};}")
        if st["surface"] and (allow_empty or st["cards"]+st["canvas"]>0): return st
        time.sleep(.1)
    raise RuntimeError("board not ready: "+json.dumps(st,ensure_ascii=False))

def wait_until(fn,timeout=10000,interval=.05):
    t=time.time()+timeout/1000; last=None
    while time.time()<t:
        last=fn()
        if last: return last
        time.sleep(interval)
    return last

if __name__=="__main__":
    ap=argparse.ArgumentParser(); ap.add_argument("--dist",type=Path,required=True); ap.add_argument("--backend-src",default="D:/qio-dev/worktrees/qio-p3b-f/backend/src"); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--smoke",action="store_true"); a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
