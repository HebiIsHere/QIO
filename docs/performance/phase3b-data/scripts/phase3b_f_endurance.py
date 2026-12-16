# -*- coding: utf-8 -*-
"""Agent F endurance runner: one persistent page/context, real frontend+real backend+fake provider, no locator/ElementHandle/console retention.
Self-check first; then >=1500 operations and >=3600s same page/context without refresh/restart. Honest partial logs if interrupted.
"""
from __future__ import annotations
import os,sys,json,time,argparse,datetime,hashlib,shutil,traceback
from pathlib import Path
from playwright.sync_api import sync_playwright
import phase3b_f_runtime as R, phase3b_f_browser as B, phase3b_f_core as CORE, phase3b_f_fixtures as FX, phase3b_f_formal as F

def snap(bp,label):
    try: bp.cdp.send("HeapProfiler.collectGarbage"); bp.cdp.send("HeapProfiler.collectGarbage")
    except Exception: pass
    return {"label":label,"at":R.now_iso(),"heap":bp.heap(),"dom":bp.dom(),"metrics":bp.metrics(),"leak":bp.page.evaluate("()=>Object.assign({},window.__fLeak||{})"),"pageErrors":bp.page_errors[-10:],"external":bp.external[-10:]}

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--version",required=True); ap.add_argument("--dist",type=Path,required=True); ap.add_argument("--backend-src",type=Path,required=True); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--ops",type=int,default=1500); ap.add_argument("--duration",type=int,default=3600); ap.add_argument("--self-check",action="store_true"); ap.add_argument("--clear-runtime",action="store_true"); a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True); runtime=R.EVIDENCE/"runtime"; data=runtime/"endurance-backend-data"
    if a.clear_runtime and data.exists() and data.resolve().is_relative_to(runtime.resolve()): shutil.rmtree(data)
    be=R.Backend(data_dir=data,port=8734); srv=R.start_fake_provider(); static=R.StaticServer(a.dist); pw=None; bp=None
    meta={"kind":"headless-endurance","version":a.version,"startedAt":R.now_iso(),"dist":str(a.dist.resolve()),"distTree":{k:CORE.tree_manifest(a.dist)[k] for k in ("count","bytes","sha256")},"backendSrc":str(a.backend_src.resolve()),"opsTarget":a.ops,"durationTarget":a.duration,"selfCheck":a.self_check,"isTauriRelease":False,"noLocatorOrElementHandle":True}
    log=[]; snaps=[]; errors=[]
    def save():
        (a.out/"raw.json").write_text(json.dumps({"meta":meta,"snapshots":snaps,"operations":log,"errors":errors},ensure_ascii=False,indent=2),encoding="utf-8")
    try:
        be.start(a.backend_src); be.seed_fake(srv.server_port); pw=sync_playwright().start(); bid=F.prepare_active_board(be,a.dist,static.url,pw); meta["activeBoardId"]=bid
        ds=FX.make_fixedvisible(500); view={"x":0,"y":0,"scale":1}; be.reset_board(ds,bid,view)
        bp=B.ServedProduction(pw,a.dist,static.url,be.token,view=view,board_id=bid)
        bp.page.add_init_script((Path(__file__).resolve().parent/"phase3b_f_observer_leak.js").read_text(encoding="utf-8"))
        bp.page.reload(wait_until="load",timeout=30000); B.wait_board(bp.page,30000); B.wait_until(lambda:F.topic_state_id(bp)==bid,timeout=12000); bp.page.wait_for_timeout(500)
        snaps.append(snap(bp,"H0")); save()
        start=time.time(); deadline=start+a.duration; target=a.ops if not a.self_check else min(a.ops,30); i=0; last_snap=start
        while i<target and time.time()<deadline:
            kind=["pan","zoom","viewAll","dragCard"][i%4]; ok=False; detail=None
            try:
                if kind=="pan":
                    pt=F.find_blank_point(bp); bp.page.mouse.move(pt["x"],pt["y"]); bp.page.mouse.down(); bp.page.mouse.move(pt["x"]+40,pt["y"]+20,steps=4); bp.page.mouse.up(); bp.page.wait_for_timeout(80); ok=True
                elif kind=="zoom":
                    pt=F.find_blank_point(bp); bp.page.mouse.move(pt["x"],pt["y"]); bp.page.mouse.wheel(0,-120 if (i//4)%2==0 else 120); bp.page.wait_for_timeout(80); ok=True
                elif kind=="viewAll":
                    r=bp.page.evaluate("()=>{const e=document.querySelector('[data-im=\"view-all\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
                    if r: bp.page.mouse.click(r["x"],r["y"]); bp.page.wait_for_timeout(120); ok=True
                    else: detail="view-all button not visible"
                else:
                    pt=F.find_card_point(bp,["f%05d"%k for k in range(1,21)])
                    if pt:
                        bp.page.mouse.move(pt["x"],pt["y"]); bp.page.mouse.down(); bp.page.mouse.move(pt["x"]-20,pt["y"]-10,steps=3); bp.page.mouse.up(); bp.page.wait_for_timeout(120); ok=True
                    else: detail="no visible DOM card"
            except Exception as ex: detail=str(ex)[:250]
            i+=1; log.append({"i":i,"kind":kind,"ok":ok,"detail":detail,"t":round(time.time()-start,3)})
            if i%25==0:
                save(); print("op",i,"ok",ok,"elapsed",round(time.time()-start,1),flush=True)
            if time.time()-last_snap>=max(60,a.duration/2):
                snaps.append(snap(bp,"M" if len(snaps)==1 else "S%d"%len(snaps))); last_snap=time.time(); save()
            if a.self_check and i>=target: break
        snaps.append(snap(bp,"E")); meta["finishedAt"]=R.now_iso(); meta["operations"]=i; meta["elapsedSec"]=round(time.time()-start,2); meta["successes"]=sum(1 for x in log if x["ok"]); meta["failures"]=sum(1 for x in log if not x["ok"]); meta["complete"]=bool(i>=a.ops and time.time()-start>=a.duration and not a.self_check)
        save(); print("DONE",json.dumps({k:meta.get(k) for k in ("operations","elapsedSec","successes","failures","complete")},ensure_ascii=False),flush=True)
    except Exception as ex:
        errors.append({"fatal":str(ex)[:600],"trace":traceback.format_exc()[-1500:]}); save(); print("FATAL",str(ex)[:500],flush=True)
    finally:
        try:
            if bp: bp.close()
            if pw: pw.stop()
            static.stop(); srv.shutdown(); be.stop()
        except Exception: pass
if __name__=="__main__": main();
