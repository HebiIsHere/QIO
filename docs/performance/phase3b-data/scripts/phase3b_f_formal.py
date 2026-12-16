# -*- coding: utf-8 -*-
"""Agent F independent Phase 3B formal measurement runner (headless production browser + real backend).
Timing is isolated from screenshots/heaps/logs/geometry. Raw samples stay in ignored .evidence; committed summaries are separate.
"""
from __future__ import annotations
import os, sys, json, time, re, argparse, datetime, hashlib, statistics, traceback, shutil
from pathlib import Path
import psutil
from playwright.sync_api import sync_playwright
import phase3b_f_runtime as R
import phase3b_f_browser as B
import phase3b_f_core as CORE
import phase3b_f_fixtures as FX

def topic_state_id(bp):
    try:
        log=json.loads(bp.js())
        paths=[x.get("path","") for x in log.get("requests",[]) if x.get("path","").endswith("/state") and x.get("kind")=="response"]
        ids=[m.group(1) for pth in paths for m in [re.match(r"/api/interactive/boards/([^/]+)/state",pth)] if m]
        return next((x for x in ids if x!="board_default"),None)
    except Exception: return None

def prepare_active_board(be,dist,static_url,pw):
    """First real app boot creates/binds the topic board; discover its id from actual state request."""
    bp=B.ServedProduction(pw,dist,static_url,be.token)
    try:
        B.wait_board(bp.page,30000,allow_empty=True)
        bid=B.wait_until(lambda: topic_state_id(bp),timeout=12000)
        if not bid: raise RuntimeError("no topic board state request observed")
        return bid
    finally: bp.close()

def open_sample(pw,dist,static_url,token,bid,view,viewport=(1656,1026)):
    bp=B.ServedProduction(pw,dist,static_url,token,viewport=viewport,view=view,board_id=bid)
    B.wait_board(bp.page,30000)
    B.wait_until(lambda: topic_state_id(bp)==bid,timeout=12000)
    bp.page.wait_for_timeout(350)
    # wait for render counts stable (DOM full cards + lite canvas debug count only for settling, never for accounting)
    last=None; stable=0; deadline=time.time()+8
    while time.time()<deadline:
        st=bp.page.evaluate("()=>{const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); return {cards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length, lite:c?Number(c.dataset.liCardCount||0):0};}")
        key=(st["cards"],st["lite"])
        if key==last and (st["cards"]+st["lite"])>0: stable+=1
        else: stable=0
        if stable>=3: break
        last=key; bp.page.wait_for_timeout(100)
    return bp

def find_card_point(bp, expected_ids):
    return bp.page.evaluate("""(ids)=>{const vp=document.querySelector('.board-viewport').getBoundingClientRect(); for(const id of ids){const e=document.querySelector('[data-im="card"][data-card-id="'+id+'"]'); if(!e)continue; const r=e.getBoundingClientRect(); const x=r.x+r.width/2,y=r.y+r.height/2; if(x<vp.left+8||x>vp.right-8||y<vp.top+8||y>vp.bottom-8)continue; const hit=document.elementFromPoint(x,y); if(hit&&hit.closest('[data-im="card"][data-card-id="'+id+'"]'))return {id,x,y,rect:{x:r.x,y:r.y,w:r.width,h:r.height}};} return null;}""",expected_ids)

def find_blank_point(bp):
    return bp.page.evaluate("""()=>{const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(let y=r.top+4;y<r.bottom-4;y+=3){for(let x=r.left+4;x<r.right-4;x+=3){const e=document.elementFromPoint(x,y); if(e===vp||(e&&e.classList&&(e.classList.contains('board-viewport')||e.classList.contains('board-surface'))))return {x,y};}} return {x:r.left+r.width/2,y:r.top+r.height/2,fallback:true};}""")

def install_action_watch(bp):
    bp.page.evaluate("""()=>{const w=window.__fAction={down:null,up:null,change:null,initial:getComputedStyle(document.querySelector('.board-surface')).transform,active:true}; const d=(e)=>{if(w.down===null)w.down=performance.now();}; const u=(e)=>{if(w.down!==null&&w.up===null)w.up=performance.now();}; document.addEventListener('pointerdown',d,true); document.addEventListener('pointerup',u,true); w.cleanup=()=>{document.removeEventListener('pointerdown',d,true);document.removeEventListener('pointerup',u,true);w.active=false;};}""")

def action_watch_result(bp):
    return bp.page.evaluate("""()=>{const w=window.__fAction; if(w&&w.cleanup)w.cleanup(); return {down:w&&w.down,up:w&&w.up,initial:w&&w.initial,final:getComputedStyle(document.querySelector('.board-surface')).transform};}""")

def measure_action(bp,kind,expected_ids):
    """Timing only: no screenshot, heap, geometry snapshot, or log reads inside timed region."""
    target=None
    if kind=="dragCard":
        target=find_card_point(bp,expected_ids)
        if not target: return {"kind":kind,"valid":False,"error":"no visible DOM card point"}
    elif kind in ("pan","zoom"):
        target=find_blank_point(bp)
    install_action_watch(bp)
    bp.frames_start()
    t0=time.perf_counter()
    if kind=="dragCard":
        bp.page.mouse.move(target["x"],target["y"]); bp.page.wait_for_timeout(40); bp.page.mouse.down(); bp.page.wait_for_timeout(20)
        for i in range(1,11): bp.page.mouse.move(target["x"]-6*i,target["y"]-4*i); bp.page.wait_for_timeout(16)
        bp.page.mouse.up(); bp.page.wait_for_timeout(120)
    elif kind=="pan":
        bp.page.mouse.move(target["x"],target["y"]); bp.page.wait_for_timeout(40); bp.page.mouse.down(); bp.page.wait_for_timeout(20)
        for i in range(1,9): bp.page.mouse.move(target["x"]+11.25*i,target["y"]+6.875*i); bp.page.wait_for_timeout(16)
        bp.page.mouse.up(); bp.page.wait_for_timeout(120)
    elif kind=="viewAll":
        target=bp.page.evaluate("()=>{const e=document.querySelector('[data-im=\"view-all\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
        if not target: return {"kind":kind,"valid":False,"error":"view-all button missing"}
        bp.page.mouse.click(target["x"],target["y"]); bp.page.wait_for_timeout(450)
    elif kind=="zoom":
        bp.page.mouse.move(target["x"],target["y"]); bp.page.wait_for_timeout(60)
        for i in range(6): bp.page.mouse.wheel(0,-120); bp.page.wait_for_timeout(30)
        bp.page.wait_for_timeout(120)
    wall=round((time.perf_counter()-t0)*1000,3)
    fr=bp.frames_end(settle_ms=30)
    w=action_watch_result(bp)
    out={"kind":kind,"target":target,"driverWallMs":wall,"eventMs":round(w["up"]-w["down"],3) if w.get("down") is not None and w.get("up") is not None else None,"frames":fr,"initialTransform":w.get("initial"),"finalTransform":w.get("final")}
    if kind=="dragCard":
        # Verify movement via DOM geometry only after timing ends.
        after=bp.page.evaluate("""(id)=>{const e=document.querySelector('[data-im="card"][data-card-id="'+id+'"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};}""",target["id"])
        out["afterRect"]=after; out["moved"]=bool(after and (abs(after["x"]-target["rect"]["x"])>1 or abs(after["y"]-target["rect"]["y"])>1))
    elif kind=="pan":
        out["moved"]=bool(w.get("initial")!=w.get("final"))
    elif kind in ("zoom","viewAll"):
        try:
            s0=CORE.parse_transform(w["initial"])["scale"]; s1=CORE.parse_transform(w["final"])["scale"]; out["scaleBefore"]=s0; out["scaleAfter"]=s1; out["moved"]=abs(s1-s0)>0.005
        except Exception as ex: out["moved"]=False; out["parseError"]=str(ex)[:150]
    if kind in ("zoom","viewAll"): out["valid"]=bool(out.get("moved") and fr.get("frames",0)>0 and wall>0)
    else: out["valid"]=bool(out.get("eventMs") is not None and out.get("eventMs",0)>0 and out.get("moved") and fr.get("frames",0)>0)
    return out

def observe(bp,ds,view,shot_path=None,do_heap=True):
    """Separate observation phase: geometry, screenshot, heap, logs, resources. Not part of timing."""
    snap=bp.snapshot(); px=bp.canvas_sample()
    if not snap.get("ok"): return {"ok":False,"snapshot":snap}
    wv=CORE.world_view(snap["viewport"]["w"],snap["viewport"]["h"],snap["transform"])
    full_ids=[x["id"] for x in snap.get("fullCards",[])]
    # Baseline B has no lightweight canvas. For T, pixel sampling is added separately; never trust internal counters.
    lite_ids=[]; lite_evidence=None
    if snap.get("lite"):
        try:
            tr=CORE.parse_transform(snap["transform"]); lite_evidence=bp.canvas_card_sample(ds["cards"],tr,snap["viewport"]); lite_ids=lite_evidence.get("paintedIds",[])
        except Exception as ex: lite_evidence={"error":str(ex)[:300],"paintedIds":[]}
    acc=CORE.evaluate_render_accounting(ds["cards"],wv,full_ids,lite_ids,[])
    out={"ok":True,"snapshot":snap,"worldView":wv,"accounting":acc,"canvasSample":px,"liteAvailable":bool(snap.get("lite")),"liteEvidence":lite_evidence}
    if shot_path: out["screenshot"]=bp.screenshot(shot_path)
    if do_heap:
        try: bp.cdp.send("HeapProfiler.collectGarbage"); bp.cdp.send("HeapProfiler.collectGarbage")
        except Exception: pass
        out["heapAfterGC"]=bp.heap(); out["domCounters"]=bp.dom(); out["metrics"]=bp.metrics()
    out["pageErrors"]=bp.page_errors[:10]; out["consoleErrors"]=bp.console[-10:]; out["externalRequests"]=bp.external[:10]
    out["failedRequests"]=[f for f in bp.failed if "ERR_ABORTED" not in f.get("error","")][:10]
    return out

def scenario_specs(which,attachments=None):
    specs=[]
    if which in ("all","fixedvisible","pilot"):
        for n in ([100,250,500,1000,2000] if which!="pilot" else [100,1000]):
            specs.append({"name":"fv%d"%n,"dataset":lambda n=n: FX.make_fixedvisible(n),"view":{"x":0,"y":0,"scale":1},"actions":["dragCard","pan","zoom"]})
    if which in ("all","density"):
        for label,scale in [("d12",1.8),("d20",1.4),("d56",.75),("d90",.6),("d255",.36)]:
            acts=["dragCard","pan","zoom"] if scale>=.45 else ["pan","zoom"]
            specs.append({"name":"density1000_"+label,"dataset":lambda: FX.make_density(1000),"view":{"x":0,"y":0,"scale":scale},"actions":acts})
        specs.append({"name":"density1000_d1000_viewall","dataset":lambda: FX.make_density(1000),"view":{"x":0,"y":0,"scale":1},"viewAll":True,"actions":["zoom"]})
    if which in ("all","mixed"):
        for n in [100,250,500]:
            specs.append({"name":"mixed%d"%n,"dataset":lambda n=n: FX.make_fixedvisible(n,mixed=True,attachments=attachments),"view":{"x":0,"y":0,"scale":1},"actions":["dragCard","pan","zoom"]})
    return specs

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--viewport",default="1656x1026"); ap.add_argument("--version",required=True); ap.add_argument("--dist",type=Path,required=True); ap.add_argument("--backend-src",type=Path,required=True); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--rounds",type=int,default=10); ap.add_argument("--warmup",type=int,default=1); ap.add_argument("--scenarios",default="pilot"); ap.add_argument("--only",default=""); ap.add_argument("--expected-exe-sha256",default=""); ap.add_argument("--clear-runtime",action="store_true"); a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True); runtime=R.EVIDENCE/"runtime"; runtime.mkdir(parents=True,exist_ok=True)
    data=runtime/"formal-backend-data"
    if a.clear_runtime and data.exists() and data.resolve().is_relative_to(runtime.resolve()): shutil.rmtree(data)
    be=R.Backend(data_dir=data,port=8734); srv=R.start_fake_provider(); static=R.StaticServer(a.dist); pw=None
    meta={"kind":"headless-production-browser-formal","version":a.version,"startedAt":R.now_iso(),"dist":str(a.dist.resolve()),"distTree":{k:CORE.tree_manifest(a.dist)[k] for k in ("count","bytes","sha256")},"backendSrc":str(a.backend_src.resolve()),"rounds":a.rounds,"warmup":a.warmup,"scenarios":a.scenarios,"isTauriRelease":False,"python":sys.version,"edge":R.EDGE,"viewport":[int(a.viewport.split("x")[0]),int(a.viewport.split("x")[1])],"dpr":1,"timingSeparatedFromObservation":True}
    samples=[]; errors=[]
    def save():
        (a.out/"raw.json").write_text(json.dumps({"meta":meta,"samples":samples,"errors":errors},ensure_ascii=False,indent=2),encoding="utf-8")
    try:
        be.start(a.backend_src); be.seed_fake(srv.server_port); meta["health"]=be.health
        attachments=None
        if a.scenarios in ("all","mixed"):
            import phase3b_f_attachments as ATT
            attachments,upload_res=ATT.prepare(be); meta["attachments"]=attachments; meta["attachmentUpload"]={"created":len(upload_res.get("created",{})),"failed":upload_res.get("failed",{})}
        pw=sync_playwright().start(); bid=prepare_active_board(be,a.dist,static.url,pw); meta["activeBoardId"]=bid
        specs=scenario_specs(a.scenarios,attachments)
        if a.only: specs=[sp for sp in specs if sp["name"] in a.only.split(",")]
        for spec in specs:
            ds=spec["dataset"](); view=spec["view"]
            for rep in range(a.warmup+a.rounds):
                warm=rep<a.warmup; rec={"scenario":spec["name"],"version":a.version,"round":rep,"warmup":warm,"startedAt":R.now_iso()}
                bp=None
                try:
                    seeded=be.reset_board(ds,bid,view); rec["seed"]={"counts":seeded["digest"]["counts"],"sameSemantic":seeded.get("sameSemantic")}
                    vp=tuple(int(x) for x in a.viewport.split("x"))
                    t_open=time.perf_counter(); bp=open_sample(pw,a.dist,static.url,be.token,bid,view,viewport=vp); rec["openMs"]=round((time.perf_counter()-t_open)*1000,3)
                    if spec.get("viewAll"):
                        rec["setupViewAll"]=measure_action(bp,"viewAll",[]); bp.page.wait_for_timeout(250)
                    # observation before actions (separate from timing)
                    pre=observe(bp,ds,view,shot_path=(a.out/"shots"/(spec["name"]+"-r%02d-pre.png"%rep)) if rep in (0,a.warmup) else None,do_heap=False)
                    rec["pre"]=pre
                    if not pre.get("ok"): raise RuntimeError("pre observation not ok")
                    rec["timings"]={}
                    for act in spec["actions"]:
                        try: rec["timings"][act]=measure_action(bp,act,pre["accounting"]["expectedVisibleIds"])
                        except Exception as ex: rec["timings"][act]={"kind":act,"valid":False,"error":str(ex)[:300]}
                        bp.page.wait_for_timeout(250)
                    post=observe(bp,ds,view,shot_path=(a.out/"shots"/(spec["name"]+"-r%02d-post.png"%rep)) if rep in (0,a.warmup) else None,do_heap=True)
                    rec["post"]=post
                    pa=pre.get("accounting",{}); qa=post.get("accounting",{})
                    rec["valid"]=bool(pre.get("ok") and post.get("ok") and pa.get("coverageComplete") and not pa.get("missing") and pa.get("duplicateCount")==0 and pa.get("disjoint") and qa.get("coverageComplete") and not qa.get("missing") and qa.get("duplicateCount")==0 and not post.get("pageErrors") and not post.get("externalRequests") and all(v.get("valid") for v in rec["timings"].values()))
                    rec["finishedAt"]=R.now_iso()
                except Exception as ex:
                    rec["valid"]=False; rec["error"]=str(ex)[:500]; rec["trace"]=traceback.format_exc()[-1200:]; errors.append({"scenario":spec["name"],"round":rep,"error":str(ex)[:500]})
                finally:
                    if bp: bp.close()
                samples.append(rec); save()
                print(spec["name"],rep,"warm" if warm else "valid",rec.get("valid"),"open",rec.get("openMs"),"expVis",rec.get("pre",{}).get("accounting",{}).get("expectedVisible"),"full",rec.get("pre",{}).get("accounting",{}).get("fullMounted"),"timings",{k:v.get("eventMs") for k,v in rec.get("timings",{}).items()},flush=True)
        meta["finishedAt"]=R.now_iso()
    except Exception as ex:
        errors.append({"fatal":str(ex)[:700],"trace":traceback.format_exc()[-1800:]}); meta["fatal"]=str(ex)[:700]
    finally:
        try:
            if pw: pw.stop()
            static.stop(); srv.shutdown(); be.stop()
        except Exception: pass
        save()
    print("DONE",len(samples),"errors",len(errors),flush=True)

if __name__=="__main__": main();