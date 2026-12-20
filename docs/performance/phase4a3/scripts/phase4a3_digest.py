# -*- coding: utf-8 -*-
"""Full descriptive analysis over formal raw rounds (S0-S4). Prints a compact human-readable digest to stdout."""
import json, sys, statistics, math
from pathlib import Path
HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
def load(p): return json.loads(Path(p).read_text(encoding="utf-8"))

def stats(vals):
    v=[x for x in vals if isinstance(x,(int,float)) and not isinstance(x,bool)]
    if not v: return None
    return {"n":len(v),"values":[round(x,3) for x in v],"median":round(statistics.median(v),3),"min":round(min(v),3),"max":round(max(v),3)}

def opening_stats(sc,n):
    rs=[load(DATA/sc/("r%d"%i)/"round.json") for i in range(1,n+1)]
    out={"rounds":[]}
    for r in rs:
        out["rounds"].append({"valid":r["valid"],"reasons":r["invalidReasons"],"phase":r.get("opening",{}).get("phase"),"rel":r.get("opening",{}).get("relativeMs"),"reads":(r.get("openingValidation") or {}).get("attachmentContentRequestCount"),"bytes":(r.get("openingValidation") or {}).get("attachmentContentBytes")})
    for k in ["T0","T1","T2","T3","T4","T5","T7","T8","T9"]:
        s=stats([r.get("opening",{}).get("relativeMs",{}).get(k) for r in rs]); 
        if s: out[k]=s
    return out

def res_sample(r):
    s=r.get("snapshot") or {}; u=s.get("url") or {}; dom=s.get("dom") or {}
    return {"domCards":r.get("domCards"),"imgCovers":r.get("imgCovers"),"imgReady":r.get("imgReady"),"heapUsed":(r.get("pageMemory") or {}).get("usedJSHeapSize"),"heapTotal":(r.get("pageMemory") or {}).get("totalJSHeapSize"),
            "urlCreated":u.get("createdTotal"),"urlRevoked":u.get("revokedTotal"),"urlActive":u.get("activeUrls"),"activeBlobBytes":u.get("activeBlobBytes"),
            "decodeCalls":(s.get("decode") or {}).get("calls"),"decodeTotalMs":(s.get("decode") or {}).get("durationTotalMs"),"decodeMaxMs":(s.get("decode") or {}).get("durationMaxMs"),
            "bitmapsCreate":(s.get("imageBitmap") or {}).get("createCalls"),"bitmapsClose":(s.get("imageBitmap") or {}).get("closeCalls"),"bitmapTheoreticalBytes":(s.get("imageBitmap") or {}).get("theoreticalDecodedBytesCreatedTotal"),"bitmapPeakOpen":(s.get("imageBitmap") or {}).get("peakOpenEstimate"),
            "urlDomImagesCover":((dom.get("cardDomImages") or {}).get("cover") or {}).get("count"),"theoreticalDecodedLoaded":((dom.get("cardDomImages") or {}).get("cover") or {}).get("theoreticalDecodedBytesLoaded"),"view":r.get("view"),"lite":r.get("lite")}

def mon_stats(rs, keys):
    out={}
    for ridx,r in enumerate(rs):
        ms=r.get("monitorSummaryFull") or {}
        o=ms.get("owned") or {}; sy=ms.get("system") or {}
        out.setdefault("peakRssGiB",[]).append(round(o.get("peak_rss_sum_bytes",0)/1024**3,3) if o.get("peak_rss_sum_bytes") else None)
        out.setdefault("peakPrivateGiB",[]).append(round(o.get("peak_private_sum_bytes",0)/1024**3,3) if o.get("peak_private_sum_bytes") else None)
        out.setdefault("peakUssGiB",[]).append(round(o.get("peak_uss_sum_bytes",0)/1024**3,3) if o.get("peak_uss_sum_bytes") else None)
        out.setdefault("sysCpuAvg",[]).append(sy.get("cpu_percent_avg")); out.setdefault("sysCpuPeak",[]).append(sy.get("cpu_percent_peak"))
        out.setdefault("ownedCpuAvg",[]).append(o.get("cpu_percent_avg")); out.setdefault("ownedCpuPeak",[]).append(o.get("cpu_percent_peak"))
        out.setdefault("availMinGiB",[]).append(sy.get("vm_available_min_gib")); out.setdefault("measurementPythonPeakRssMiB",[]).append(round((ms.get("measurement_python") or {}).get("rss_bytes_peak",0)/1048576,1) if ms.get("measurement_python") else None)
        out.setdefault("samples",[]).append(ms.get("sample_count")); out.setdefault("durationS",[]).append(ms.get("duration_s"))
        out.setdefault("hardExceed",[]).append(sum(1 for e in ms.get("exceedances",[]) if e.get("severity")=="hard")); out.setdefault("heuristicExceed",[]).append(sum(1 for e in ms.get("exceedances",[]) if e.get("severity")=="heuristic"))
    return out



def resource_details():
    out = {}
    for sc, n in (("S0", 2), ("S1", 3), ("S2", 3), ("S3", 2)):
        rows = []
        for i in range(1, n + 1):
            d = DATA / sc / ("r%d" % i)
            r = load(d / "round.json")
            tagged = {}
            for key in ("M0", "M1", "M1b", "M2", "M3", "M5", "M6", "M7", "M8", "M8b", "M9", "M9-after-exit", "M10-after-exit-settle", "M10-after-reenter", "M8-reenter-idle", "M9b-after-exit2"):
                if key in r and isinstance(r.get(key), dict) and "tag" in r[key]:
                    tagged[r[key]["tag"]] = r[key]
            if isinstance(r.get("gestures"), dict):
                for key in ("M6", "M7", "M8"):
                    if key in r["gestures"].get("steps", {}) and isinstance(r["gestures"]["steps"][key], dict):
                        tagged[r["gestures"]["steps"][key].get("tag", key)] = r["gestures"]["steps"][key]
            row = {"round": i}
            for f in sorted(d.glob("resource-*.json")):
                tag = f.stem.replace("resource-", "")
                snap = load(f)
                s = snap.get("snapshot") or {}
                dom = s.get("dom") or {}
                ci = (dom.get("cardDomImages") or {}).get("cover") or {}
                ur = s.get("url") or {}
                rv = tagged.get(tag) or {}
                row[tag] = {"activeUrls": ur.get("activeUrls"), "created": ur.get("createdTotal"), "revoked": ur.get("revokedTotal"), "activeBlobBytesMB": round((ur.get("activeBlobBytes") or 0) / 1048576, 2), "coverDom": ci.get("count"), "coverComplete": ci.get("complete"), "coverPending": ci.get("pending"), "theoreticalDecodedLoadedMB": round((ci.get("theoreticalDecodedBytesLoaded") or 0) / 1048576, 1), "decodeCalls": (s.get("decode") or {}).get("calls"), "decodeTotalMs": round((s.get("decode") or {}).get("durationTotalMs") or 0, 1), "bitmapCreate": (s.get("imageBitmap") or {}).get("createCalls"), "bitmapClose": (s.get("imageBitmap") or {}).get("closeCalls"), "bitmapOpen": (s.get("imageBitmap") or {}).get("openEstimate"), "domCards": rv.get("domCards"), "imgCovers": rv.get("imgCovers"), "imgReady": rv.get("imgReady"), "pageHeapUsedMB": round(((rv.get("pageMemory") or {}).get("usedJSHeapSize") or 0) / 1048576, 2), "pageHeapTotalMB": round(((rv.get("pageMemory") or {}).get("totalJSHeapSize") or 0) / 1048576, 2), "lite": rv.get("lite"), "view": rv.get("view")}
            rows.append(row)
        out[sc] = rows
    return out


def s4_details():
    r = load(DATA / "S4" / "round.json")
    out = {"valid": r.get("valid"), "invalidReasons": r.get("invalidReasons"), "errors": r.get("errors"), "cycles": []}
    for cy in r.get("cycles", []):
        c = {"cycle": cy["cycle"], "openingRel": cy.get("opening", {}).get("relativeMs"), "openingValid": cy.get("valid"), "reads": cy.get("openingReqSummary")}
        for k, v in cy.items():
            if isinstance(v, dict) and v.get("tag") and ("view" in v or "domCards" in v):
                m = {"tag": v.get("tag"), "wall": v.get("wall"), "domCards": v.get("domCards"), "imgCovers": v.get("imgCovers"), "imgReady": v.get("imgReady"), "view": v.get("view"), "lite": v.get("lite"), "heapUsedMB": round(((v.get("pageMemory") or {}).get("usedJSHeapSize") or 0) / 1048576, 2), "phase": v.get("phase"), "boardSurface": v.get("boardSurface")}
                c[k] = m
        out["cycles"].append(c)
    ms = r.get("monitorSummaryFull") or {}
    out["monitor"] = {"peakRssGiB": round((ms.get("owned", {}).get("peak_rss_sum_bytes") or 0) / 1024**3, 3), "peakPrivateGiB": round((ms.get("owned", {}).get("peak_private_sum_bytes") or 0) / 1024**3, 3), "peakUssGiB": round((ms.get("owned", {}).get("peak_uss_sum_bytes") or 0) / 1024**3, 3), "sysCpuAvg": ms.get("system", {}).get("cpu_percent_avg"), "sysCpuPeak": ms.get("system", {}).get("cpu_percent_peak"), "ownedCpuAvg": ms.get("owned", {}).get("cpu_percent_avg"), "ownedCpuPeak": ms.get("owned", {}).get("cpu_percent_peak"), "availMinGiB": ms.get("system", {}).get("vm_available_min_gib"), "samples": ms.get("sample_count"), "durationS": ms.get("duration_s"), "exceedances": [(e.get("code"), e.get("severity"), e.get("value")) for e in ms.get("exceedances", [])], "measurementPythonPeakRssMiB": round(((ms.get("measurement_python") or {}).get("rss_bytes_peak") or 0) / 1048576, 1)}
    return out

if __name__=="__main__":
    for sc,n in [("S0",2),("S1",3),("S2",3),("S3",2)]:
        o=opening_stats(sc,n); print("====",sc); print(json.dumps({k:v for k,v in o.items() if k!="rounds"},ensure_ascii=False)); print("rounds",[(r["valid"],r["phase"],r["reasons"],r["reads"],r["bytes"]) for r in o["rounds"]])
        rs=[load(DATA/sc/("r%d"%i)/"round.json") for i in range(1,n+1)]
        print("monitor", json.dumps(mon_stats(rs,None),ensure_ascii=False))
        # snapshots resources
        for i,r in enumerate(rs):
            print(" r%d snapshots:"%(i+1), {k:(res_sample(r[k]) if k in r else None) for k in ["M0","M2","M3","M5","M9-after-exit","M9"]})
        if sc=="S1":
            for i,r in enumerate(rs):
                print(" r%d reenter"%(i+1), r["reenter"]["relativeMs"], "valid",r["reenter"]["reenterValidation"]["valid"], "reads",r["reenter"]["reenterValidation"]["contentRequests"],"bytes",r["reenter"]["reenterValidation"]["contentBytes"],"regionPan",r["regionPan"]["imageReady"].get("elapsedMs"),"return",r["regionReturn"]["imageReady"].get("elapsedMs"), "panTy",r["regionPan"]["view"]["ty"],"backTy",r["regionReturn"]["view"]["ty"])
        if sc in ("S2","S3"):
            for i,r in enumerate(rs):
                g=r.get("gestures") or {}
                print(" r%d gesture segs"%(i+1), [(s["label"],s["endSummary"]["durationMs"],s["endSummary"]["raf"]["samples"],s["endSummary"]["raf"]["p50"],s["endSummary"]["raf"]["p95"],s["endSummary"]["raf"]["max"],s["endSummary"]["raf"]["over33_3"],s["endSummary"]["raf"]["over50"],s["endSummary"]["raf"]["over100"],s["endSummary"]["raf"]["over250"],s["endSummary"]["longtasks"]["overlapCount"],s["endSummary"]["longtasks"]["overlapMaxMs"]) for s in g.get("segments",[])])
                print(" r%d idle"%(i+1), g.get("idle",{}).get("summary",{}).get("idle",{}).get("p50"), "hz",g.get("rAFIdleHz"), "saved",g.get("savedBackendState"))
                for s in g.get("segments",[]):
                    a=s.get("action") or {}
                    if s["label"] in ("pan","drag-text","drag-image","zoom-continuous","lite-out","restore-normal"):
                        print("   ",s["label"], {k:a.get(k) for k in ("wallMs","events","dxPx","dyPx","scaleBefore","scaleAfter","scale","zoomMs","toNormalMs","imagesReadyElapsedMs","firstValidMs","visibleCards","domCards") if k in a}, "lite", (a.get("lite") or {}).get("ok"), (a.get("lite") or {}).get("waitedMs"))
    # S4
    r=load(DATA/"S4"/"round.json"); print("==== S4 valid",r["valid"],r["invalidReasons"],r["errors"],"cycles",len(r["cycles"]))
    for cy in r["cycles"]:
        print(" cycle",cy["cycle"],"rel",cy["opening"]["relativeMs"],"valid",cy["valid"],"reads",cy["openingReqSummary"])
        print("   snaps",{k:res_sample(cy[k]) for k in cy if isinstance(cy.get(k),dict) and k.startswith("M") and "tag" in cy.get(k,{})} if False else {k:(res_sample(cy[k]) if isinstance(cy.get(k),dict) and "tag" in cy[k] else None) for k in cy if k.startswith("M")})
    ms=r.get("monitorSummaryFull") or {}; print(" monitor peaks",mon_stats([r],None)); 
    for name in ["M0"]:
        print(" ",name,res_sample(r[name]))