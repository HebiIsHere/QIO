# -*- coding: utf-8 -*-
"""Agent F true Windows Tauri Release + WebView2 desktop harness (isolated data dirs, local fake provider only).
Never labels browser data as desktop. Verifies exe SHA before launch. No production edits.
"""
from __future__ import annotations
import os, sys, json, time, argparse, hashlib, subprocess, shutil, urllib.request, datetime, re, traceback
from pathlib import Path
import psutil
from playwright.sync_api import sync_playwright
import phase3b_f_runtime as R
import phase3b_f_core as CORE
import phase3b_f_fixtures as FX
import phase3b_f_browser as B

HERE=Path(__file__).resolve().parent

def wait_cdp(port,timeout=70,proc=None):
    deadline=time.time()+timeout; last=None
    while time.time()<deadline:
        if proc is not None and proc.poll() is not None: raise RuntimeError("Tauri exited early code=%s"%proc.returncode)
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/json/version"%port,timeout=2) as f: return json.loads(f.read())
        except Exception as ex: last=str(ex); time.sleep(.4)
    raise RuntimeError("CDP not ready: "+str(last))

def connect_page(pw,port,timeout=35):
    deadline=time.time()+timeout; last=None
    while time.time()<deadline:
        try:
            b=pw.chromium.connect_over_cdp("http://127.0.0.1:%d"%port,timeout=5000)
            pages=[p for c in b.contexts for p in c.pages]
            if pages: return b,pages
        except Exception as ex: last=repr(ex)[:220]
        time.sleep(.4)
    raise RuntimeError("CDP connect failed: "+str(last))

class TauriSession:
    def __init__(self,exe,data_dir,webview_dir,port=None):
        self.exe=Path(exe).resolve(); self.data=Path(data_dir).resolve(); self.webview=Path(webview_dir).resolve(); self.port=port or R.free_port(); self.proc=None; self.pw=None; self.browser=None; self.page=None; self.cdp=None; self.api=None; self.page_errors=[]
    def start(self,timeout=75):
        cache_dir=R.EVIDENCE/"runtime"/"model-cache"/"bge-small-zh-v1.5"
        if not (cache_dir/"model.onnx").is_file(): raise RuntimeError("refusing Tauri launch: local model cache missing at %s; would trigger network download"%cache_dir)
        if (self.exe.parent/"models").exists(): raise RuntimeError("refusing Tauri launch: exe copy still has bundled models dir (its old-format .ready overwrites pack fingerprint)")
        self.data.mkdir(parents=True,exist_ok=True); self.webview.mkdir(parents=True,exist_ok=True); (self.data/"logs").mkdir(exist_ok=True)
        target_model=self.data/"models"/"bge-small-zh-v1.5"; target_model.mkdir(parents=True,exist_ok=True)
        for f in cache_dir.iterdir():
            if f.is_file() and f.name!=".ready" and not (target_model/f.name).exists(): shutil.copy2(f,target_model/f.name)
        (target_model/".ready").write_text("bge-small-zh-v1.5:fp32:9e1a582d241c79940b15a36cfb0327057ec6b7f04880c183d4d2ea7d1768012f:5",encoding="ascii")
        local_root=self.webview.parent/"localappdata"; appdata_root=self.data.parent/"appdata"; local_root.mkdir(parents=True,exist_ok=True); appdata_root.mkdir(parents=True,exist_ok=True)
        env={k:v for k,v in os.environ.items() if not k.startswith(("QIO_","WEBVIEW2_","VITE_")) and not k.lower().endswith("_proxy")}
        env.update({"QIO_DATA_DIR":str(self.data),"QIO_WEBVIEW_DATA_DIR":str(self.webview),"WEBVIEW2_USER_DATA_FOLDER":str(self.webview),"LOCALAPPDATA":str(local_root),"APPDATA":str(appdata_root),"WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS":"--remote-debugging-port=%d --remote-allow-origins=* --user-data-dir=%s"%(self.port,self.webview),"QIO_LOG":"INFO","NO_PROXY":"127.0.0.1,localhost","HTTP_PROXY":"http://127.0.0.1:9","HTTPS_PROXY":"http://127.0.0.1:9","ALL_PROXY":"http://127.0.0.1:9"})
        self.out=open(self.data/"logs"/"stdout.log","wb"); self.err=open(self.data/"logs"/"stderr.log","wb")
        self.proc=subprocess.Popen([str(self.exe)],cwd=str(self.exe.parent),env=env,stdin=subprocess.DEVNULL,stdout=self.out,stderr=self.err,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.cdp_version=wait_cdp(self.port,timeout=timeout,proc=self.proc)
        self.pw=sync_playwright().start(); self.browser,pages=connect_page(self.pw,self.port,timeout=35); self.page=pages[0]
        self.page.on("pageerror",lambda e:self.page_errors.append(str(e)[:400]))
        self.page.wait_for_function("()=>document.body.innerText.length>0",timeout=30000); self.page.wait_for_timeout(500)
        self.cdp=self.page.context.new_cdp_session(self.page); self.cdp.send("Performance.enable")
        return self
    def backend_info(self,timeout=35):
        deadline=time.time()+timeout; last=None
        while time.time()<deadline:
            try:
                info=self.page.evaluate("async()=>await window.__TAURI_INTERNALS__.invoke('qio_backend_info')")
                if info and info.get("port") and info.get("token"): return info
                last=repr(info)[:200]
            except Exception as ex: last=repr(ex)[:240]
            time.sleep(.4)
        raise RuntimeError("qio_backend_info not ready: "+str(last))
    def req(self,path,data=None,method=None):
        h={"Authorization":"Bearer "+self.api["token"],"Content-Type":"application/json"}
        req=urllib.request.Request("http://127.0.0.1:%d%s"%(self.api["port"],path),headers=h,data=None if data is None else json.dumps(data,ensure_ascii=False).encode("utf-8"),method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(req,timeout=45) as r: return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as ex:
            raise RuntimeError("desktop HTTP %s %s: %s"%(ex.code,path,ex.read().decode("utf-8","ignore")[:800]))
    def wait_ready(self,timeout=60):
        deadline=time.time()+timeout; last=None
        while time.time()<deadline:
            try:
                h=self.req("/api/health")
                if isinstance(h,dict) and h.get("status")=="ok": return h
            except Exception as ex: last=str(ex)[:220]
            time.sleep(.5)
        raise RuntimeError("desktop backend not ready: "+str(last))
    def seed_fake(self,provider_port):
        cr=self.req("/api/credentials")
        if not cr.get("credentials"):
            self.req("/api/credentials",{"provider":"custom","kind":"openai","endpoint":"http://127.0.0.1:%d/v1"%provider_port,"secret":"sk-qio-synthetic-fake-local-provider","default_model":"fake-model","tags":["main-loop"]},method="POST")
        st=self.req("/api/onboarding/status")
        if not st.get("wizard_seen"): self.req("/api/onboarding/seen",{})
        if not st.get("done"):
            try:
                if not st.get("has_name"): self.req("/api/onboarding/profile",{"name":"F Synthetic","intro":"local synthetic fixture only","tags":[{"key":"focus","value":"performance"}],"style":"concise","goals":["measure"]},method="POST")
                self.req("/api/onboarding/complete",{})
            except Exception as ex: st["completeError"]=str(ex)[:300]
        if not st.get("hint_dismissed"): self.req("/api/onboarding/hint",{"dismissed":True})
        return self.req("/api/onboarding/status")
    def reset_board(self,ds,bid):
        cur=self.req("/api/interactive/boards/%s/state"%bid); seq=int(cur.get("seq") or 0); payload=FX.state_payload(ds,bid,seq)
        self.req("/api/interactive/boards/%s/state"%bid,{"state":payload,"reason":"agent-f-desktop-fixture"},method="PUT")
        st=self.req("/api/interactive/boards/%s/state"%bid); d=FX.semantic_digest(st["state"]); exp=FX.semantic_digest(payload)
        if d["counts"]!=exp["counts"]: raise RuntimeError("desktop seed count mismatch %r vs %r"%(d["counts"],exp["counts"]))
        return {"digest":d,"sameSemantic":d["semanticSha256"]==exp["semanticSha256"],"seqBefore":seq,"seqAfter":st.get("seq")}
    def stop(self):
        try:
            if self.browser: self.browser.close()
        except Exception: pass
        try:
            if self.pw: self.pw.stop()
        except Exception: pass
        if self.proc is not None:
            try:
                p=psutil.Process(self.proc.pid); procs=[p]+p.children(recursive=True)
                for x in procs:
                    try:x.terminate()
                    except Exception:pass
                psutil.wait_procs([p],timeout=5)
                for x in procs:
                    try:x.kill()
                    except Exception:pass
            except Exception:pass
        self.proc=None; self.browser=None; self.pw=None; self.page=None
    def webview_cmdline(self):
        try:
            for p in psutil.Process(self.proc.pid).children(recursive=True):
                if p.name().lower()=="msedgewebview2.exe":
                    cmd=" ".join(p.cmdline())
                    if "--embedded-browser-webview=1" in cmd and ("--webview-exe-name=%s"%self.exe.name) in cmd: return cmd
        except Exception: pass
        return None
    def snapshot(self): return self.page.evaluate((HERE/"phase3b_f_observer_snapshot.js").read_text(encoding="utf-8"))
    def metrics(self):
        ms=self.cdp.send("Performance.getMetrics")["metrics"]; return {x["name"]:x["value"] for x in ms}
    def heap(self):
        try:return self.cdp.send("Runtime.getHeapUsage")
        except Exception as ex:return {"error":str(ex)[:200]}
    def dom(self):
        try:return self.cdp.send("Memory.getDOMCounters")
        except Exception as ex:return {"error":str(ex)[:200]}
    def screenshot(self,path):
        path=Path(path); path.parent.mkdir(parents=True,exist_ok=True); self.page.screenshot(path=str(path),full_page=False); return {"path":str(path),"bytes":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}

def process_snapshot(root_pid):
    rows=[]; cats={}
    try: root=psutil.Process(root_pid); procs=[root]+root.children(recursive=True)
    except psutil.NoSuchProcess: procs=[]
    for p in procs:
        try:
            with p.oneshot():
                name=p.name(); n=name.lower(); cat="qio_main" if n in ("qio-b.exe","qio-t.exe","qio.exe") else "backend" if "qio-backend" in n else "webview2" if "msedgewebview2" in n else "other"
                mi=p.memory_info(); ct=p.cpu_times(); row={"pid":p.pid,"ppid":p.ppid(),"name":name,"category":cat,"rss":int(mi.rss),"private":int(getattr(mi,"private",0)),"pagefile":int(getattr(mi,"pagefile",0)),"cpu_user":round(ct.user,4),"cpu_system":round(ct.system,4),"threads":p.num_threads(),"handles":p.num_handles() if hasattr(p,"num_handles") else None}
                rows.append(row); c=cats.setdefault(cat,{"count":0,"rss":0,"private":0,"pagefile":0,"cpu_user":0.0,"cpu_system":0.0}); c["count"]+=1; c["rss"]+=row["rss"]; c["private"]+=row["private"]; c["pagefile"]+=row["pagefile"]; c["cpu_user"]+=row["cpu_user"]; c["cpu_system"]+=row["cpu_system"]
        except (psutil.NoSuchProcess,psutil.AccessDenied,psutil.ZombieProcess): pass
    return {"ts":R.now_iso(),"rootPid":root_pid,"processes":rows,"categories":cats,"totalRss":sum(r["rss"] for r in rows),"totalPrivate":sum(r["private"] for r in rows),"note":"RSS working sets are not exclusive physical memory; private is private commit."}

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--exe",type=Path,required=True); ap.add_argument("--expected-sha256",required=True); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--data-dir",type=Path,required=True); ap.add_argument("--webview-dir",type=Path,required=True); ap.add_argument("--smoke",action="store_true"); a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True); ver=CORE.verify_artifact(a.exe,a.expected_sha256)
    meta={"kind":"windows-tauri-release-webview2","at":R.now_iso(),"exe":ver,"isTauriRelease":True,"dataDir":str(a.data_dir.resolve()),"webviewDir":str(a.webview_dir.resolve()),"fakeProviderOnly":True,"noExternalNetworkProxy":"127.0.0.1:9"}
    if not ver["ok"]: raise SystemExit("exe SHA mismatch: %r"%ver)
    srv=R.start_fake_provider(); sess=None
    try:
        sess=TauriSession(a.exe,a.data_dir,a.webview_dir); sess.start(); sess.api=sess.backend_info(); meta["backendInfo"]={"port":sess.api["port"],"tokenPresent":bool(sess.api.get("token"))}; meta["cdpVersion"]=sess.cdp_version; meta["health"]=sess.wait_ready(60)
        meta["onboardingAfterSeed"]=sess.seed_fake(srv.server_port)
        wv_cmd=sess.webview_cmdline(); meta["webviewCmdline"]=wv_cmd
        m=re.search(r"--user-data-dir=([^ ]+)",wv_cmd or ""); meta["webviewUserDataDir"]=m.group(1) if m else None
        if not m or not Path(m.group(1)).resolve().is_relative_to(sess.webview.resolve()): raise RuntimeError("WebView2 user-data-dir is not isolated: %r"%meta["webviewUserDataDir"])
        # reload after backend seed so onboarding store reads done=true
        sess.page.reload(wait_until="load",timeout=30000); sess.page.wait_for_function("()=>document.body.innerText.length>0",timeout=30000); sess.page.wait_for_timeout(500)
        # close onboarding wizard if still open (fresh desktop backend may reject complete without verified credential)
        close_pt=sess.page.evaluate("()=>{const e=document.querySelector('[role=\"dialog\"][aria-label=\"首次引导\"] .onboarding-close'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
        if close_pt: sess.page.mouse.click(close_pt["x"],close_pt["y"]); sess.page.wait_for_timeout(400); meta["closedOnboarding"]=True
        # click interactive mode via real pointer coordinates (no locator retention)
        pt=sess.page.evaluate("()=>{const e=document.querySelector('[data-target-mode=\"interactive\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
        if not pt: raise RuntimeError("interactive mode switch not found")
        sess.page.mouse.click(pt["x"],pt["y"]); sess.page.wait_for_function("()=>!!document.querySelector('.board-surface')",timeout=30000); sess.page.wait_for_timeout(900)
        # discover topic board id from resource timing / backend state paths
        entries=sess.page.evaluate("()=>performance.getEntriesByType('resource').map(e=>e.name).filter(n=>n.includes('/api/interactive/boards/')&&n.endsWith('/state'))")
        ids=[m.group(1) for u in entries for m in [re.search(r"/api/interactive/boards/([^/]+)/state",u)] if m]; bid=next((x for x in ids if x!="board_default"),"board_default"); meta["activeBoardId"]=bid; meta["stateEntries"]=entries[-6:]
        ds=FX.make_fixedvisible(100); meta["seeded"]=sess.reset_board(ds,bid)
        # reload with explicit view cache for both keys
        view=ds["initialView"]
        sess.page.evaluate("(a)=>{for(const k of a.keys)localStorage.setItem('qio-board-view:'+k,JSON.stringify(a.view));localStorage.setItem('qio-board-hint-seen','1');}",{"keys":[bid,"board_default"],"view":view})
        sess.page.reload(wait_until="load",timeout=30000); sess.page.wait_for_function("()=>!!document.querySelector('.board-surface')",timeout=30000); sess.page.wait_for_timeout(1200)
        snap=sess.snapshot(); meta["snapshot"]=snap; meta["screenshot"]=sess.screenshot(a.out/("desktop-%s-smoke.png"%sess.exe.stem)); meta["pageErrors"]=sess.page_errors; meta["metrics"]=sess.metrics(); meta["heap"]=sess.heap(); meta["domCounters"]=sess.dom(); meta["processes"]=process_snapshot(sess.proc.pid)
        wv=CORE.world_view(snap["viewport"]["w"],snap["viewport"]["h"],snap["transform"]); acc=CORE.evaluate_render_accounting(ds["cards"],wv,[x["id"] for x in snap.get("fullCards",[])],[],[])
        meta["accounting"]=acc; meta["ok"]=bool(snap.get("ok") and acc["coverageComplete"] and acc["actualVisible"]==acc["expectedVisible"] and not acc["missing"] and acc["duplicateCount"]==0 and not sess.page_errors)
        (a.out/"desktop-B-smoke.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps({"ok":meta["ok"],"exe":ver["actualSha256"],"cards":len(snap.get("fullCards",[])),"expectedVisible":acc["expectedVisible"],"fullMounted":acc["fullMounted"],"transform":snap.get("transform"),"viewport":snap.get("viewport"),"screenshot":meta["screenshot"],"pageErrors":sess.page_errors,"processes":{k:v["count"] for k,v in meta["processes"]["categories"].items()}},ensure_ascii=False),flush=True)
    finally:
        try:
            if sess: sess.stop()
            srv.shutdown()
        except Exception: pass
if __name__=="__main__": main();
