# -*- coding: utf-8 -*-
"""Phase 4A2 summarizer: reads probe raw.json -> performance-B/T/summary, environment/build-identity/cache-lifecycle JSON."""
from __future__ import annotations
import argparse, datetime, hashlib, json, statistics, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
DATA = HERE.parent

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
def med(vals):
    vals=[v for v in vals if isinstance(v,(int,float))]
    return round(statistics.median(vals),3) if vals else None
def pct(b,t):
    if not isinstance(b,(int,float)) or not isinstance(t,(int,float)) or b==0: return None
    return round((t-b)/b*100.0, 2)

def sample_metrics(s):
    sc=s.get("scenario"); net=s.get("network") or {}; t=s.get("timings") or {}
    if sc in ("A-empty","A-ready","B","C"):
        init=(s.get("steps") or {}).get("initial") or {}
        h=init.get("hook") or {}; p42=s.get("p42") or {}
        imgs=init.get("images") or []
    else:
        h=s.get("hook") or {}; p42=s.get("p42") or {}; imgs=[]
        init={}
    d=(p42.get("decodedTotals") or {}) if isinstance(p42,dict) else {}
    base={
        "openToReadyMs": t.get("openToReadyMs"),
        "fullContentReads": net.get("fullContentReads"), "fullContentBytes": net.get("fullContentBytes"),
        "rangeContentReads": net.get("rangeContentReads"), "rangeContentBytes": net.get("rangeContentBytes"),
        "previewReads": net.get("previewReads"), "previewBytes": net.get("previewBytes"),
        "previewPending": net.get("previewPending"), "verifyReads": net.get("verifyReads"), "verifyBytes": net.get("verifyBytes"),
        "legacyPreviewReads": net.get("legacyPreviewReads"), "metadataReads": net.get("metadataReads"),
        "totalImageTransferBytes": net.get("totalImageTransferBytes"),
        "failedRequests": net.get("failedRequests"), "cancelledRequests": net.get("cancelledRequests"), "boardWrites": net.get("boardWrites"),
        "sseReconnects": net.get("sseReconnects", 0),
        "previewGenerationCount": h.get("previewGenerationCount"), "generationDurationMsTotal": h.get("generationDurationMsTotal"),
        "generationDurationMsMax": h.get("generationDurationMsMax"), "peakConcurrentGenerations": h.get("peakConcurrentGenerationsFromProcess"),
        "sourceReadBytes": h.get("sourceReadBytes"), "digestReadBytes": h.get("digestReadBytes"),
        "previewGenerationFailures": h.get("previewGenerationFailures"),
        "elementDecodes": d.get("elementDecodes"), "imageDecodeCount": d.get("imageDecodeCount"), "originalScaleDecoded": d.get("originalScaleDecoded"), "previewScaleDecoded": d.get("previewScaleDecoded"),
        "imageNaturalDims": [{"id":i.get("id"),"w":i.get("naturalWidth"),"h":i.get("naturalHeight")} for i in imgs][:8],
    }
    if sc in ("A-empty","A-ready","B","C"):
        base["schedulerStatsDelta"]=h.get("schedulerStatsDelta"); base["cacheStatsDelta"]=h.get("cacheStatsDelta"); base["cacheAfter"]=h.get("cacheAfter")
    else:
        base["zoomOut1LiteReadyMs"]=t.get("zoomOut1LiteReadyMs"); base["zoomIn1ImagesReadyMs"]=t.get("zoomIn1ImagesReadyMs")
        base["zoomOut2LiteReadyMs"]=t.get("zoomOut2LiteReadyMs"); base["zoomIn2ImagesReadyMs"]=t.get("zoomIn2ImagesReadyMs")
        base["zoomReturnReadyMs"]=t.get("zoomReturnReadyMs"); base["previewByTier"]=net.get("previewByTier")
        base["scales"]=(s.get("evidence") or {}).get("scales"); base["litePainted"]=(s.get("evidence") or {}).get("litePainted")
        base["decodesAtFinal"]=d.get("imageDecodeCount"); base["origScaleDecodedAtFinal"]=d.get("originalScaleDecoded"); base["previewScaleDecodedAtFinal"]=d.get("previewScaleDecoded")
    return base

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--raw", required=True); ap.add_argument("--out", default=str(DATA)); ap.add_argument("--label", default="formal-2")
    a=ap.parse_args(); raw=json.loads(Path(a.raw).read_text(encoding="utf-8")); out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    samples=raw.get("samples") or []
    scenarios=[]
    for s in samples:
        if s.get("scenario") not in scenarios: scenarios.append(s.get("scenario"))
    perf={"B":{},"T":{}}; summary={"generatedAt":now_iso(),"mode":raw.get("mode"),"scenarioOrder":scenarios,"totalSamples":len(samples),"validSamples":sum(1 for s in samples if s.get("valid")),"invalid":[]}
    for sc in scenarios:
        for v in ("B","T"):
            rows=[s for s in samples if s.get("scenario")==sc and s.get("version")==v and not s.get("warmup")]
            warms=[s for s in samples if s.get("scenario")==sc and s.get("version")==v and s.get("warmup")]
            formal=[s for s in rows if s.get("valid")]; validw=[s for s in warms if s.get("valid")]
            ms=[sample_metrics(s) for s in formal]; keys=[]
            for m in ms:
                for k in m:
                    if k not in keys: keys.append(k)
            perf[v][sc]={"formal":ms,"warmup":[sample_metrics(s) for s in validw],"medians":{k:med([m.get(k) for m in ms]) for k in keys if all(isinstance(m.get(k),(int,float,type(None))) for m in ms) and any(isinstance(m.get(k),(int,float)) for m in ms)},"n":{"formalValid":len(formal),"formalTotal":len(rows),"warmupValid":len(validw),"warmupTotal":len(warms)},"rawSamples":rows,"warmupSamples":warms,"validAll":all(s.get("valid") for s in rows+warms)}
            summary.setdefault("medians",{}).setdefault(sc,{})[v]=perf[v][sc]["medians"]
    for sc in scenarios:
        b=summary["medians"].get(sc,{}).get("B",{}); t=summary["medians"].get(sc,{}).get("T",{})
        summary.setdefault("comparison",{})[sc]={k:{"B":b.get(k),"T":t.get(k),"changePct":pct(b.get(k),t.get(k))} for k in sorted(set(b)|set(t))}
    (out/"performance-B.json").write_text(json.dumps({"generatedAt":now_iso(),"version":"B","sourceRaw":Path(a.raw).name,"scenarios":perf["B"],"environment":raw.get("environment"),"build":raw.get("versions",{}).get("B")},ensure_ascii=False,indent=2),encoding="utf-8")
    (out/"performance-T.json").write_text(json.dumps({"generatedAt":now_iso(),"version":"T","sourceRaw":Path(a.raw).name,"scenarios":perf["T"],"environment":raw.get("environment"),"build":raw.get("versions",{}).get("T")},ensure_ascii=False,indent=2),encoding="utf-8")
    # summary without duplicating rawSamples
    slim={"generatedAt":now_iso(),"mode":raw.get("mode"),"label":a.label,"totalSamples":len(samples),"validSamples":summary["validSamples"],"scenarios":scenarios,"n":{sc:{v:perf[v][sc]["n"] for v in ("B","T")} for sc in scenarios},"comparison":summary["comparison"],"thresholds":{
        "A3_existing_preview_transfer_reduction_min_pct":-70,"A3_ideal_pct":-85,"B1_existing_preview_ready_reduction_min_pct":-25,"B2_first_empty_ready_increase_max_pct":10,"A5_zoom_cumulative_full_reads_max":12,"A5_preview_ready_full_reads_target":0,"A4_pan_return_extra_full_reads":0}}
    (out/"performance-summary.json").write_text(json.dumps(slim,ensure_ascii=False,indent=2),encoding="utf-8")
    env={"generatedAt":now_iso(),"os":sys.platform,"pythonProbe":sys.version,"browser":"Microsoft Edge Chromium headless (Playwright chromium.launch)", "edgePath":raw.get("environment",{}).get("edge"),"viewportCssPx":raw.get("environment",{}).get("viewport"),"dpr":raw.get("environment",{}).get("dpr"),"fixtures":raw.get("environment",{}).get("fixtures"),"scenarios":scenarios,"freshCacheRule":"T: A-empty/B each sample clears cache/image-previews and restarts T backend before timed nav; B has no derived cache. A-ready/C/E: T warms required preview tiers via real HTTP before timed nav (not counted).","resetRule":"each sample new document about:blank -> app URL; board state reset via PUT before each sample; board is the topic-bound tb_ board created by first interactive open","timingDefinitions":{"openToReadyMs":"real click interactive mode button -> all 8 expected covers mounted img complete naturalWidth>0 + 2 rAF","zoomOutLiteReadyMs":"first wheel event -> lite canvas painted all image cards and full DOM image cards gone","zoomInImagesReadyMs":"first wheel-in event -> all 8 DOM cards with decoded covers + 2 rAF","imageDecodeCount":"read-only observer: HTMLImageElement load/decode elementDecodes with dims + createImageBitmap ok count"}}
    (out/"environment.json").write_text(json.dumps(env,ensure_ascii=False,indent=2),encoding="utf-8")
    build={"generatedAt":now_iso(),"baselineB":"5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f","productionT":"e70f0dc2","sourceTreeHeadAtTBuild":"f9bccfb4","note":"T dist built from f9bccfb4 source tree; later commits 2f33d3d3/3fe6b6e0 are test/docs only, production files unchanged since e70f0dc2. B dist built from 5996e4a4 tree by Lead-approved one-time build.","versions":raw.get("versions"),"probeScript":"docs/performance/phase4a2-data/scripts/phase4a2_probe.py","probeRaw":str(a.raw)}
    (out/"build-identity.json").write_text(json.dumps(build,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"summary":str(out/"performance-summary.json"),"total":len(samples),"valid":summary["validSamples"],"comparison":summary["comparison"]},ensure_ascii=False)[:2500])
if __name__=="__main__": main()
