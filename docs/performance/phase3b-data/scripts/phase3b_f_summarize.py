# -*- coding: utf-8 -*-
"""Summarize Agent F raw formal samples into lightweight committed summaries. Raw stays in ignored evidence."""
import sys, json, argparse, statistics, datetime
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import phase3b_f_core as CORE

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--raw",type=Path,required=True); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--label",default=""); a=ap.parse_args()
    d=json.loads(a.raw.read_text(encoding="utf-8")); samples=d.get("samples",[]); meta=d.get("meta",{})
    groups={}
    for s in samples:
        if s.get("warmup") or s.get("contaminated"): continue
        groups.setdefault(s["scenario"],[]).append(s)
    out={"label":a.label or meta.get("version",""),"kind":meta.get("kind"),"version":meta.get("version"),"generatedAt":datetime.datetime.now().astimezone().isoformat(timespec="seconds"),"meta":{k:meta.get(k) for k in ("startedAt","finishedAt","dist","distTree","backendSrc","rounds","warmup","scenarios","isTauriRelease","viewport","dpr","activeBoardId","health")},"rawErrors":d.get("errors",[]),"scenarios":{}}
    for name,rows in groups.items():
        valid=[r for r in rows if r.get("valid")]
        sc={"samples":len(rows),"valid":len(valid),"invalid":len(rows)-len(valid),"accounting":{},"timings":{},"memory":{},"screenshots":[]}
        if valid:
            pre=valid[0].get("pre",{}).get("accounting",{}); post=valid[0].get("post",{}).get("accounting",{})
            for k in ("total","expectedVisible","actualVisible","fullMounted","lightweightPainted","buffered","missing","duplicateCount","coverageComplete","disjoint"):
                v=pre.get(k); sc["accounting"][k]=v if not isinstance(v,list) else len(v)
            sc["accounting"]["postExpectedVisible"]=post.get("expectedVisible"); sc["accounting"]["postFullMounted"]=post.get("fullMounted"); sc["accounting"]["postMissing"]=len(post.get("missing",[])) if isinstance(post.get("missing"),list) else post.get("missing")
            sc["accounting"]["allValidCoverageComplete"]=all(r.get("pre",{}).get("accounting",{}).get("coverageComplete") and not r.get("pre",{}).get("accounting",{}).get("missing") and r.get("pre",{}).get("accounting",{}).get("duplicateCount")==0 for r in valid)
            sc["openMs"]=CORE.summarize_values([r.get("openMs") for r in valid])
            for act in ("dragCard","pan","zoom"):
                vals=[r.get("timings",{}).get(act,{}) for r in valid if r.get("timings",{}).get(act,{}).get("valid")]
                if not vals: continue
                sc["timings"][act]={"valid":len(vals),"eventMs":CORE.summarize_values([v.get("eventMs") for v in vals if v.get("eventMs") is not None]),"driverWallMs":CORE.summarize_values([v.get("driverWallMs") for v in vals]),"maxFrameGapMs":CORE.summarize_values([v.get("frames",{}).get("maxGap") for v in vals]),"over33":CORE.summarize_values([v.get("frames",{}).get("over33") for v in vals]),"over50":CORE.summarize_values([v.get("frames",{}).get("over50") for v in vals]),"frames":CORE.summarize_values([v.get("frames",{}).get("frames") for v in vals])}
            if any(r.get("setupViewAll") for r in valid):
                sv=[r["setupViewAll"] for r in valid if r.get("setupViewAll",{}).get("valid")]
                sc["timings"]["viewAllSetup"]={"valid":len(sv),"driverWallMs":CORE.summarize_values([v.get("driverWallMs") for v in sv]),"maxFrameGapMs":CORE.summarize_values([v.get("frames",{}).get("maxGap") for v in sv]),"scaleAfter":CORE.summarize_values([v.get("scaleAfter") for v in sv])}
            sc["memory"]={"heapAfterGCUsedBytes":CORE.summarize_values([r.get("post",{}).get("heapAfterGC",{}).get("usedSize") for r in valid]),"domNodes":CORE.summarize_values([r.get("post",{}).get("domCounters",{}).get("nodes") for r in valid]),"jsEventListeners":CORE.summarize_values([r.get("post",{}).get("domCounters",{}).get("jsEventListeners") for r in valid]),"cdpNodes":CORE.summarize_values([r.get("post",{}).get("metrics",{}).get("Nodes") for r in valid]),"cdpJSEventListeners":CORE.summarize_values([r.get("post",{}).get("metrics",{}).get("JSEventListeners") for r in valid])}
            sc["screenshots"]=[{"scenario":r["scenario"],"round":r["round"],"pre":r.get("pre",{}).get("screenshot",{}).get("sha256"),"post":r.get("post",{}).get("screenshot",{}).get("sha256")} for r in valid if r.get("pre",{}).get("screenshot") or r.get("post",{}).get("screenshot")]
            sc["pageErrors"]=sum(len(r.get("pre",{}).get("pageErrors",[]))+len(r.get("post",{}).get("pageErrors",[])) for r in valid)
            sc["externalRequests"]=sum(len(r.get("pre",{}).get("externalRequests",[]))+len(r.get("post",{}).get("externalRequests",[])) for r in valid)
        out["scenarios"][name]=sc
    a.out.parent.mkdir(parents=True,exist_ok=True); a.out.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"out":str(a.out),"scenarios":{k:{"valid":v["valid"],"samples":v["samples"],"expectedVisible":v["accounting"].get("expectedVisible"),"fullMounted":v["accounting"].get("fullMounted"),"dragMs":v["timings"].get("dragCard",{}).get("eventMs",{}).get("median"),"panMs":v["timings"].get("pan",{}).get("eventMs",{}).get("median"),"zoomMs":v["timings"].get("zoom",{}).get("driverWallMs",{}).get("median")} for k,v in out["scenarios"].items()}},ensure_ascii=False,indent=2))
if __name__=="__main__": main();