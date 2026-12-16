# -*- coding: utf-8 -*-
"""Agent F alternating B->T->T->B formal comparison (headless production browser + real backend)."""
from __future__ import annotations
import sys,json,time,argparse,datetime,traceback,shutil
from pathlib import Path
from playwright.sync_api import sync_playwright
import phase3b_f_runtime as R, phase3b_f_browser as B, phase3b_f_core as CORE, phase3b_f_fixtures as FX, phase3b_f_formal as F

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--b-dist",type=Path,required=True); ap.add_argument("--t-dist",type=Path,required=True); ap.add_argument("--backend-src",type=Path,required=True); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--scenarios",default="fixedvisible"); ap.add_argument("--rounds",type=int,default=10); ap.add_argument("--warmup",type=int,default=1); ap.add_argument("--viewport",default="1656x1026"); ap.add_argument("--clear-runtime",action="store_true"); a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True); runtime=R.EVIDENCE/"runtime"; data=runtime/"alternate-backend-data"
    if a.clear_runtime and data.exists() and data.resolve().is_relative_to(runtime.resolve()): shutil.rmtree(data)
    be=R.Backend(data_dir=data,port=8734); srv=R.start_fake_provider(); sb=R.StaticServer(a.b_dist,0); st=R.StaticServer(a.t_dist,0); pw=None
    meta={"kind":"headless-alternating-B-T-T-B","startedAt":R.now_iso(),"bDist":str(a.b_dist.resolve()),"tDist":str(a.t_dist.resolve()),"bTree":{k:CORE.tree_manifest(a.b_dist)[k] for k in ("count","bytes","sha256")},"tTree":{k:CORE.tree_manifest(a.t_dist)[k] for k in ("count","bytes","sha256")},"rounds":a.rounds,"warmup":a.warmup,"scenarios":a.scenarios,"isTauriRelease":False,"viewport":a.viewport}
    samples=[]; errors=[]
    def save(): (a.out/"raw.json").write_text(json.dumps({"meta":meta,"samples":samples,"errors":errors},ensure_ascii=False,indent=2),encoding="utf-8")
    try:
        be.start(a.backend_src); be.seed_fake(srv.server_port); pw=sync_playwright().start(); bid=F.prepare_active_board(be,a.b_dist,sb.url,pw); meta["activeBoardId"]=bid
        specs=F.scenario_specs(a.scenarios); vp=tuple(int(x) for x in a.viewport.split("x")); urls={"B":sb.url,"T":st.url}; dists={"B":a.b_dist,"T":a.t_dist}
        for spec in specs:
            ds=spec["dataset"](); view=spec["view"]
            # warmups B then T
            for ver in ("B","T"):
                for w in range(a.warmup):
                    rec={"scenario":spec["name"],"version":ver,"round":-1,"warmup":True}; bp=None
                    try:
                        be.reset_board(ds,bid,view); bp=F.open_sample(pw,dists[ver],urls[ver],be.token,bid,view,viewport=vp)
                        if spec.get("viewAll"): F.measure_action(bp,"viewAll",[]); bp.page.wait_for_timeout(250)
                        pre=F.observe(bp,ds,view,do_heap=False); rec["pre"]=pre; rec["timings"]={}
                        for act in spec["actions"]: rec["timings"][act]=F.measure_action(bp,act,pre["accounting"]["expectedVisibleIds"]); bp.page.wait_for_timeout(200)
                        rec["post"]=F.observe(bp,ds,view,do_heap=True); rec["valid"]=bool(pre.get("ok") and rec["post"].get("ok") and all(v.get("valid") for v in rec["timings"].values()))
                    except Exception as ex: rec["valid"]=False; rec["error"]=str(ex)[:400]
                    finally:
                        if bp: bp.close()
                    samples.append(rec); save(); print("warm",spec["name"],ver,rec.get("valid"),flush=True)
            counts={"B":0,"T":0}; cycle=["B","T","T","B"]; ci=0
            while counts["B"]<a.rounds or counts["T"]<a.rounds:
                ver=cycle[ci%4]; ci+=1
                if counts[ver]>=a.rounds: continue
                rec={"scenario":spec["name"],"version":ver,"round":counts[ver],"warmup":False}; bp=None
                try:
                    be.reset_board(ds,bid,view); t0=time.perf_counter(); bp=F.open_sample(pw,dists[ver],urls[ver],be.token,bid,view,viewport=vp); rec["openMs"]=round((time.perf_counter()-t0)*1000,3)
                    if spec.get("viewAll"): rec["setupViewAll"]=F.measure_action(bp,"viewAll",[]); bp.page.wait_for_timeout(250)
                    pre=F.observe(bp,ds,view,do_heap=False); rec["pre"]=pre; rec["timings"]={}
                    for act in spec["actions"]: rec["timings"][act]=F.measure_action(bp,act,pre["accounting"]["expectedVisibleIds"]); bp.page.wait_for_timeout(200)
                    rec["post"]=F.observe(bp,ds,view,do_heap=True); rec["valid"]=bool(pre.get("ok") and rec["post"].get("ok") and not rec["post"].get("pageErrors") and not rec["post"].get("externalRequests") and all(v.get("valid") for v in rec["timings"].values()))
                except Exception as ex: rec["valid"]=False; rec["error"]=str(ex)[:400]; errors.append({"scenario":spec["name"],"version":ver,"round":counts[ver],"error":str(ex)[:400]})
                finally:
                    if bp: bp.close()
                samples.append(rec); counts[ver]+=1; save(); print("valid",spec["name"],ver,rec["round"],rec.get("valid"),"open",rec.get("openMs"),"expVis",rec.get("pre",{}).get("accounting",{}).get("expectedVisible"),"full",rec.get("pre",{}).get("accounting",{}).get("fullMounted"),"lite",rec.get("pre",{}).get("accounting",{}).get("lightweightPainted"),"missing",len(rec.get("pre",{}).get("accounting",{}).get("missing",[])),flush=True)
        meta["finishedAt"]=R.now_iso()
    except Exception as ex: errors.append({"fatal":str(ex)[:600],"trace":traceback.format_exc()[-1500:]}); meta["fatal"]=str(ex)[:600]
    finally:
        try:
            if pw: pw.stop()
            sb.stop(); st.stop(); srv.shutdown(); be.stop()
        except Exception: pass
        save()
    print("DONE",len(samples),"errors",len(errors),flush=True)
if __name__=="__main__": main();
