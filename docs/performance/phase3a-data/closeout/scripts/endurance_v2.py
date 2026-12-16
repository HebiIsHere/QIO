"""Endurance harness: T only, 60 min in six 10-min phases. Drives real QIO browser app with local backend/fake provider."""
import sys, os, time, json, argparse, statistics, datetime, threading, math, random, re
from pathlib import Path
ACC=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ACC/"scripts"/"legacy"))
_own=list(sys.argv)
sys.argv += ["--repo",os.environ["QIO_LEGACY_REPO"],"--python",os.environ["QIO_LEGACY_PY"],"--dist",os.environ["QIO_LEGACY_DIST"],"--chrome",r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
import browser as h
sys.argv=_own
from playwright.sync_api import sync_playwright
from stats_helpers import stats
ap=argparse.ArgumentParser()
ap.add_argument("--out",type=Path,required=True)
ap.add_argument("--duration-min",type=int,default=60)
ap.add_argument("--interval-sec",type=int,default=30)
ap.add_argument("--steps",action="store_true",help="only step smoke check (not endurance)")
ap.add_argument("--cycles-per-step",type=int,default=1)
ap.add_argument("--snapshot",action="store_true")
ap.add_argument("--snapshot-phase",default="")
a=ap.parse_args()

def now(): return datetime.datetime.now().isoformat()
out=a.out; out.parent.mkdir(parents=True,exist_ok=True)
res={"kind":"endurance_t_only","version":"T fd75a29e","sha":"fd75a29ecc1602e975c10221f653f140c101a439","started":now(),"phase":"","process_samples":[],"pages":[],"cycle_snapshots":[],"errors":[],"actions":[],"fives":[],"durationMin":a.duration_min}
def save(): out.write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding="utf8")
save()
stop_evt=threading.Event()
def resource_monitor(interval):
    import psutil
    own=psutil.Process(); own_pid=own.pid
    while not stop_evt.is_set():
        t=now()
        try:
            procs=own.children(recursive=True)
            rows=[]
            for p in procs:
                try:
                    nm=p.name().lower()
                    if nm not in ("python.exe","msedge.exe","node.exe"): continue
                    mi=p.memory_info(); ct=p.cpu_times()
                    rows.append(dict(pid=p.pid,ppid=p.ppid(),name=nm,rss=mi.rss,private=getattr(mi,"private",0),cpu_seconds=round(ct.user+ct.system,3),threads=p.num_threads(),handles=p.num_handles()))
                except (psutil.NoSuchProcess,psutil.AccessDenied): pass
            backend=[x for x in rows if x["name"]=="python.exe"]
            browsers=[x for x in rows if x["name"]=="msedge.exe"]
            # role - msedge includes browser main, gpu, renderer, utility; parent ppid is pid-tree derived
            sample=dict(t=t,elapsedSec=round(time.time()-start_wall,1),phase=res["phase"],backend=backend,browsers=browsers,other=[x for x in rows if x["name"]=="node.exe"],backendRss=sum(x["rss"] for x in backend),backendPrivate=sum(x["private"] for x in backend),browserRssSum=sum(x["rss"] for x in browsers),browserPrivateSum=sum(x["private"] for x in browsers),browserCount=len(browsers))
            res["process_samples"].append(sample)
        except Exception as ex: res["errors"].append("monitor: "+str(ex)[:100])
        save(); stop_evt.wait(interval)

def q_page_metrics(page,cdp,label,gc=False):
    cdp.send("Runtime.discardConsoleEntries")
    if gc:
        for _ in range(2): cdp.send("HeapProfiler.collectGarbage")
    used=cdp.send("Runtime.getHeapUsage"); dom=cdp.send("Memory.getDOMCounters")
    live=page.evaluate("()=>({all:document.querySelectorAll('*').length,conv:document.querySelectorAll('.conversation-workspace').length,planet:document.querySelectorAll('.planet-canvas').length,path:location.pathname})")
    row={"t":now(),"label":label,"gc":gc,"heapUsed":used["usedSize"],"heapTotal":used["totalSize"],"dom":dom,"live":live}
    res["cycle_snapshots"].append(row); save(); return row

def fake_markdown_conf(n=9600, style="md", tag="耐久", delay=.004):
    h.conf.update(n=n,delay=delay,tag=tag,style=style)

start_wall=time.time()
try:
    import ctypes
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
except Exception:
    pass
with h.servers() as proc:
    # remember the isolated temp dir path for diagnostics
    h.tmpname=h.tmp.name if hasattr(h,"tmp") else ""; res["backendPid"]=proc.pid; res["isolated"]=True
    import psutil
    thread=threading.Thread(target=resource_monitor,args=(a.interval_sec,),daemon=True); thread.start()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=h.a.chrome,args=["--disable-dev-shm-usage"])
        browser_pid=None
        try:
            # Playwright gives process via browser._impl_obj._browser_process? use psutil scan fallback
            pass
        except Exception: pass
        res["browserVersion"]=browser.version
        ctx=browser.new_context(viewport={"width":1440,"height":900},device_scale_factor=1)
        page=ctx.new_page(); page.set_default_timeout(18000); cdp=ctx.new_cdp_session(page)
        page.on("pageerror",lambda e:res["errors"].append("page: "+str(e)[:200]))
        page.goto(h.base)
        def wait_js(expr,arg=None,timeout=15000):
            deadline=time.time()+timeout/1000.0
            while time.time()<deadline:
                try:
                    if page.evaluate(expr,arg): return True
                except Exception: pass
                page.wait_for_timeout(40)
            raise TimeoutError("wait_js timeout: "+expr[:80])
        wait_js("()=>document.querySelector('#composer-input')?.offsetWidth>0")
        page.wait_for_timeout(1200)
        def click(sel,dest=None):
            tok=time.perf_counter()
            pt=page.evaluate("s=>{let e=document.querySelector(s);if(!e)return null;let r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}",sel)
            if not pt: res["errors"].append("click missing "+sel); return None
            page.mouse.click(pt[0],pt[1])
            if dest:
                try: wait_js("s=>document.querySelector(s)?.offsetWidth>0",dest,9000)
                except Exception as ex: res["errors"].append("click wait "+sel+": "+str(ex)[:120])
            ms=(time.perf_counter()-tok)*1000; page.wait_for_timeout(350)
            return round(ms,1)
        chat='[data-target-mode="interactive"]'; interactive='[data-target-mode="conversation"]'; settings='button[aria-label="设置"]'; back='[data-testid="settings-back"]'
        q_page_metrics(page,cdp,"start")
        durations=a.duration_min*60
        phases=[("0-10","chat"),("10-20","board"),("20-30","settings"),("30-40","planet"),("40-50","mixed"),("50-60","idle")]
        # actual schedule compressed if duration shorter for smoke only: use duration-min
        for name,kind in phases:
            ph_start=time.time(); res["phase"]=name+":"+kind; save()
            if a.steps and time.time()>start_wall+ (int(name.split("-")[1])*60 if a.duration_min==60 else durations): break
            def remain(): return max(0, (a.duration_min*60)*(int(name.split("-")[1])/60) - (time.time()-start_wall))
            def do_chat_turn(i):
                fake_markdown_conf(n=2400,tag="耐久%02d"%i)
                pt=page.evaluate("()=>{let e=document.querySelector('#composer-input');if(!e)return null;let r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}")
                if not pt: raise RuntimeError("composer missing")
                page.mouse.click(pt[0],pt[1]); page.keyboard.press("Control+A"); page.keyboard.insert_text("耐久 %02d 请继续分段回复固定主题。"%i)
                wait_js("()=>document.querySelector('.send-btn')?.dataset.ready==='true'")
                t0=time.perf_counter(); page.keyboard.press("Enter")
                wait_js("t=>document.body.innerText.includes(t)","答复耐久%02d"%i,25000)
                dt=(time.perf_counter()-t0)*1000
                page.wait_for_timeout(300)
                # scroll conversation stream by wheel within center area (no synthetic DOM)
                page.mouse.move(700,450); page.mouse.wheel(0,700); page.wait_for_timeout(150); page.mouse.wheel(0,-700)
                page.wait_for_timeout(120)
                res["actions"].append({"kind":"chat_turn","i":i,"ms":round(dt,1)}); save()
            def do_board_cycle(i):
                ms=click(chat,'[data-target-mode="conversation"]')
                if ms is None: return
                # interact with empty/board created by real app: try double click blank board to create card; or pan/zoom via wheel and drag
                page.wait_for_timeout(600)
                try:
                    # pan by holding middle? use wheel zoom works on board; drag on blank selects; we will zoom via mouse wheel centered
                    page.mouse.move(700,450)
                    for z in [-120,-120,120,120]: page.mouse.wheel(0,z); page.wait_for_timeout(30)
                    # try double click blank board bottom area to create a fixed card (first cycle)
                    if i==0:
                        page.mouse.dblclick(1000,650)
                        page.wait_for_timeout(700)
                        try:
                            page.keyboard.press("Escape"); page.wait_for_timeout(200)
                        except Exception: pass
                    # drag a card if exists using a safe coordinate center top-left
                    info=page.evaluate("() => [...document.querySelectorAll('[data-im=\"card\"]')].slice(0,1).map(e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,id:e.dataset.cardId}})")
                    if info:
                        r=info[0]; x=r["x"]+r["w"]*0.5; y=r["y"]+18
                        page.mouse.move(x,y); page.mouse.down(); page.mouse.move(x+30,y+20,steps=4); page.mouse.up()
                        page.wait_for_timeout(300)
                    res["actions"].append({"kind":"board_cycle","i":i,"ms":ms,"cards":len(info)}); save()
                except Exception as ex: res["errors"].append("board: "+str(ex)[:140])
                click(interactive,'#composer-input')
            def do_settings_cycle(i):
                ms=click(settings,back); page.wait_for_timeout(200); ms2=click(back,'#composer-input'); page.wait_for_timeout(120)
                res["actions"].append({"kind":"settings_cycle","i":i,"toMs":ms,"backMs":ms2}); save()
            def do_planet_cycle(i):
                # open via real coordinate click on data-planet-entry
                pt=page.evaluate("()=>{let e=document.querySelector('[data-planet-entry]');if(!e)return null;let r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}")
                if not pt: res["errors"].append("no planet entry"); return
                t0=time.perf_counter(); page.mouse.click(pt[0],pt[1]); wait_js("()=>!!document.querySelector('.planet-view[data-planet-overlay] .planet-canvas')",None,8000); page.wait_for_timeout(1000)
                box=page.evaluate("()=>{let e=document.querySelector('.planet-view .planet-canvas');let b=e.getBoundingClientRect();return {x:b.x,y:b.y,w:b.width,h:b.height}}")
                cx=box["x"]+box["w"]/2; cy=box["y"]+box["h"]/2
                page.mouse.move(cx,cy); page.mouse.down(); page.mouse.move(cx+110,cy+30,steps=8); page.mouse.up(); page.wait_for_timeout(1200)
                page.mouse.wheel(0,-120); page.wait_for_timeout(300); page.mouse.wheel(0,120)
                bp=page.evaluate("()=>{let e=document.querySelector('.planet-view [aria-label=\"收起星球，回到对话\"]');if(!e)return null;let r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}")
                if bp: page.mouse.click(bp[0],bp[1]); page.wait_for_timeout(1200)
                res["actions"].append({"kind":"planet_cycle","i":i,"ms":round((time.perf_counter()-t0)*1000,1)}); save()
            if kind=="idle":
                # strictly idle until phase deadline (monitor still samples)
                while remain()>0: time.sleep(min(5,remain()))
            else:
                i=0
                while remain()>0.5:
                    try:
                        if kind=="chat": do_chat_turn(i)
                        elif kind=="board": do_board_cycle(i)
                        elif kind=="settings": do_settings_cycle(i)
                        elif kind=="planet": do_planet_cycle(i)
                        elif kind=="mixed":
                            if i%4==0: do_chat_turn(i+500)
                            elif i%4==1: do_board_cycle(i)
                            elif i%4==2: do_settings_cycle(i)
                            else: do_planet_cycle(i)
                        i+=1
                    except Exception as ex:
                        res["errors"].append(kind+": "+repr(ex)[:200]); save()
                        try: page.goto(h.base); wait_js("()=>!!document.querySelector('#composer-input')")
                        except Exception: pass
                    if i%5==0: q_page_metrics(page,cdp,kind+"_cycle_%d"%i)
            try: q_page_metrics(page,cdp,kind+"_end")
            except Exception as ex: res["errors"].append("metric: "+str(ex)[:120])
            if a.snapshot_phase==kind:
                try:
                    sf=a.out.with_suffix(".heapsnapshot")
                    with open(sf,"w",encoding="utf8") as fh:
                        cdp.on("HeapProfiler.addHeapSnapshotChunk",lambda d:fh.write(d["chunk"]))
                        cdp.send("HeapProfiler.takeHeapSnapshot",dict(reportProgress=False,captureNumericValue=False))
                    res["snapshot"]=str(sf); save()
                except Exception as ex: res["errors"].append("snapshot: "+str(ex)[:120])
            res["fives"].append({"phase":name,"kind":kind,"t":now(),"completed":int(i) if kind!="idle" else None,"heap":res["cycle_snapshots"][-1]["heapUsed"] if res["cycle_snapshots"] else None}); save()
        stop_evt.set()
        # controlled post-run memory check
        try: q_page_metrics(page,cdp,"post_idle",gc=True); page.wait_for_timeout(1200); q_page_metrics(page,cdp,"post_idle_gc_1s",gc=True)
        except Exception as ex: res["errors"].append("post gc: "+str(ex)[:120])
        if a.snapshot:
            try:
                sf=a.out.with_suffix(".heapsnapshot")
                with open(sf,"w",encoding="utf8") as fh:
                    cdp.on("HeapProfiler.addHeapSnapshotChunk",lambda d:fh.write(d["chunk"]))
                    cdp.send("HeapProfiler.takeHeapSnapshot",dict(reportProgress=False,captureNumericValue=False))
                res["snapshot"]=str(sf); save()
            except Exception as ex: res["errors"].append("snapshot: "+str(ex)[:120])
        browser.close()
res["finished"]=now(); res["actualDurationSec"]=round(time.time()-start_wall,1); save()
try:
    import ctypes
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
except Exception:
    pass