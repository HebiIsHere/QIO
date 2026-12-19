# -*- coding: utf-8 -*-
"""Phase 4A2 cache / decode / resource lifecycle evidence builder (read-only over raw.json + background-generation-cost.json).

Writes docs/performance/phase4a2-data/cache-lifecycle.json. It does NOT modify raw.json or the F-verified
performance-B/T/summary JSONs; it surfaces cache state, URL/Blob lifecycle, browser decode dimensions, memory snapshots,
hook coverage and cancellation/SSE breakdown that the compact summarizer did not carry.
"""
from __future__ import annotations
import argparse, datetime, json, statistics
from pathlib import Path
HERE = Path(__file__).resolve().parent
DATA = HERE.parent

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
def _net(s):
    if s.get("scenario") in ("A-empty", "A-ready", "B", "C"):
        return ((s.get("steps") or {}).get("initial") or {}).get("network") or {}
    return s.get("network") or {}
def _hook(s):
    if s.get("scenario") in ("A-empty", "A-ready", "B", "C"):
        return ((s.get("steps") or {}).get("initial") or {}).get("hook") or {}
    return s.get("hook") or {}
def _p42(s):
    p = s.get("p42")
    if not p: p = (s.get("memory") or {}).get("p42") or {}
    return p or {}
def _aborted(net):
    ab = net.get("abortedDetails") or []
    sse = [a for a in ab if str(a.get("path", "")).startswith("/api/events")]
    att = [a for a in ab if str(a.get("path", "")).startswith("/api/attachments/")]
    other = [a for a in ab if a not in sse and a not in att]
    return {"total": len(ab), "sseTeardownAborts": len(sse), "attachmentAborts": len(att), "otherAborts": len(other), "attachmentAbortKinds": sorted({str(a.get("kind")) for a in att}), "attachmentAbortErrors": sorted({str(a.get("error")) for a in att})}

def _preview_uniqueness(net):
    from collections import Counter
    pairs = [(str(p.get("path")), str(p.get("tier"))) for p in (net.get("preview200Pairs") or [])]
    c = Counter(pairs)
    return {"preview200Reads": len(pairs), "uniqueContentTierPairs": len(c), "duplicateReads": sum(v - 1 for v in c.values() if v > 1), "duplicates": [{"path": k[0], "tier": k[1], "count": v} for k, v in c.items() if v > 1]}

def _sample_row(s):
    h = _hook(s); p = _p42(s); net = _net(s); mem = s.get("memory") or {}
    u = p.get("objectUrls") or {}; cb = p.get("createImageBitmap") or {}; d = p.get("decodedTotals") or {}
    return {
        "round": s.get("round"), "valid": s.get("valid"), "invalidReasons": s.get("invalidReasons") or [],
        "hookAvailable": bool(h.get("available")), "hookNote": h.get("note"),
        "previewGenerationCountInWindow": h.get("previewGenerationCount"), "generationDurationMsTotalInWindow": h.get("generationDurationMsTotal"),
        "sourceReadBytesInWindow": h.get("sourceReadBytes"), "digestReadBytesInWindow": h.get("digestReadBytes"),
        "peakConcurrentGenerationsFromProcess": h.get("peakConcurrentGenerationsFromProcess"),
        "schedulerStatsDelta": h.get("schedulerStatsDelta"), "cacheStatsDelta": h.get("cacheStatsDelta"), "cacheAfter": h.get("cacheAfter"),
        "objectUrls": {k: u.get(k) for k in ("created", "revoked", "active", "peakActive", "activeBytes", "createdLargeBlobGe1MB", "createdSmallBlobLt1MB")},
        "decodedTotals": d, "createImageBitmap": {"calls": cb.get("calls"), "ok": cb.get("ok"), "failed": cb.get("failed"), "outputs": cb.get("outputs"), "inputSizes": cb.get("inputSizes")},
        "domImgCount": p.get("domImgCount"), "domBlobImgCount": p.get("domBlobImgCount"),
        "jsHeapUsedBytes": (mem.get("heap") or {}).get("usedSize"), "domNodes": (mem.get("dom") or {}).get("nodes"), "backendRssBytes": (mem.get("backend") or {}).get("rssBytes"),
        "cancelledRequests": net.get("cancelledRequests"), "sseReconnects": net.get("sseReconnects"), "failedRequests": net.get("failedRequests"), "previewEndpointUnsupported": net.get("previewEndpointUnsupported"),
        "abortedBreakdown": _aborted(net),
        "previewDownloadUniqueness": _preview_uniqueness(net),
    }

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--raw", default=r"D:\qio-dev\QIO_Phase4A2_Acceptance\probe-formal-2\raw.json"); ap.add_argument("--gen-cost", default=str(DATA / "background-generation-cost.json")); ap.add_argument("--out", default=str(DATA))
    a = ap.parse_args(); raw = json.loads(Path(a.raw).read_text(encoding="utf-8")); samples = raw.get("samples") or []
    scenarios = []
    for s in samples:
        if s["scenario"] not in scenarios: scenarios.append(s["scenario"])
    per = {}
    for sc in scenarios:
        per[sc] = {}
        for v in ("B", "T"):
            formal = [s for s in samples if s["scenario"] == sc and s["version"] == v and not s.get("warmup")]
            warm = [s for s in samples if s["scenario"] == sc and s["version"] == v and s.get("warmup")]
            per[sc][v] = {"formal": [_sample_row(s) for s in formal], "warmup": [_sample_row(s) for s in warm]}
    # cache budget / eviction observations (T only; B has no derived cache)
    t_rows = [r for sc in per for r in per[sc]["T"]["formal"] + per[sc]["T"]["warmup"]]
    entries = [r["cacheAfter"].get("entries") for r in t_rows if isinstance(r.get("cacheAfter"), dict) and isinstance(r["cacheAfter"].get("entries"), (int, float))]
    bytes_ = [r["cacheAfter"].get("bytes") for r in t_rows if isinstance(r.get("cacheAfter"), dict) and isinstance(r["cacheAfter"].get("bytes"), (int, float))]
    evict = [r["cacheStatsDelta"].get("evictions") for r in t_rows if isinstance(r.get("cacheStatsDelta"), dict) and isinstance(r["cacheStatsDelta"].get("evictions"), (int, float))]
    max_bytes = [r["cacheAfter"].get("max_bytes") for r in t_rows if isinstance(r.get("cacheAfter"), dict) and isinstance(r["cacheAfter"].get("max_bytes"), (int, float))]
    # hook coverage
    t_formal = [s for s in samples if s["version"] == "T" and not s.get("warmup")]; b_formal = [s for s in samples if s["version"] == "B" and not s.get("warmup")]
    t_missing = [{"scenario": s["scenario"], "round": s.get("round"), "orderIndex": s.get("orderIndex"), "note": _hook(s).get("note")} for s in t_formal if not _hook(s).get("available")]
    # background generation cost (separate run)
    bgc = None
    gp = Path(a.gen_cost)
    if gp.is_file():
        g = json.loads(gp.read_text(encoding="utf-8")); bgc = {"generatedAt": g.get("generatedAt"), "note": g.get("note"), "results": []}
        for r in g.get("results") or []:
            h = r.get("hookDeltaWindow") or {}
            bgc["results"].append({"scenario": r.get("scenario"), "openToReadyMs": r.get("openToReadyMs"), "genAllDoneAfterClickMs": r.get("genAllDoneAfterClickMs"), "genAllDoneAfterReadyMs": r.get("genAllDoneAfterReadyMs"), "allPreviews200": r.get("allPreviews200"), "pollCount": r.get("pollCount"), "previewGenerationCount": h.get("previewGenerationCount"), "generationDurationMsTotal": h.get("generationDurationMsTotal"), "generationDurationMsMax": h.get("generationDurationMsMax"), "generationDurationsMs": [e.get("durationMs") for e in (h.get("previewGenerationEvents") or [])], "generationPreviewBytesTotal": h.get("generationPreviewBytesTotal"), "peakConcurrentGenerationsFromProcess": h.get("peakConcurrentGenerationsFromProcess"), "sourceReadBytes": h.get("sourceReadBytes"), "digestReadBytes": h.get("digestReadBytes"), "digestCalls": h.get("digestCalls"), "digestCallsCaptureBytesTrue": h.get("digestCallsCaptureBytesTrue"), "digestCallsVerifyOnly": h.get("digestCallsVerifyOnly"), "schedulerStatsDelta": h.get("schedulerStatsDelta"), "cacheAfter": h.get("cacheAfter"), "snapshotByOrigin": h.get("snapshotByOrigin")})
    # cancellation / SSE breakdown totals
    all_rows = [r for sc in per for v in ("B", "T") for r in per[sc][v]["formal"] + per[sc][v]["warmup"]]
    sse_aborts = sum(r["abortedBreakdown"]["sseTeardownAborts"] for r in all_rows); att_aborts = sum(r["abortedBreakdown"]["attachmentAborts"] for r in all_rows)
    # memory ranges from raw snapshots (not carried into compact performance JSONs)
    mem_ranges = {}
    for v in ("B", "T"):
        rows = [s for s in samples if s["version"] == v and not s.get("warmup")]
        heap = [((s.get("memory") or {}).get("heap") or {}).get("usedSize") for s in rows]; rss = [((s.get("memory") or {}).get("backend") or {}).get("rssBytes") for s in rows]; nodes = [((s.get("memory") or {}).get("dom") or {}).get("nodes") for s in rows]
        heap = [x for x in heap if isinstance(x, (int, float))]; rss = [x for x in rss if isinstance(x, (int, float))]; nodes = [x for x in nodes if isinstance(x, (int, float))]
        mem_ranges[v] = {"jsHeapUsedBytesMin": min(heap) if heap else None, "jsHeapUsedBytesMax": max(heap) if heap else None, "backendProcessTreeRssBytesMin": min(rss) if rss else None, "backendProcessTreeRssBytesMax": max(rss) if rss else None, "domNodesMin": min(nodes) if nodes else None, "domNodesMax": max(nodes) if nodes else None}
    # observed runtime interpreter (from raw env + final T hook stats)
    hook_py = None
    try:
        hs = json.loads((Path(a.raw).parent / "hook-stats" / "stats.T.json").read_text(encoding="utf-8")); hook_py = hs.get("python")
    except Exception: pass
    doc = {
        "generatedAt": now_iso(), "sourceRaw": a.raw, "sourceBackgroundGenerationCost": str(gp) if gp.is_file() else None,
        "observedRuntime": {"probePython": (raw.get("environment") or {}).get("python"), "backendHookPython": hook_py, "note": "Formal probe/backends ran under the system Python 3.12.10 (Pillow 12.2.0, fastapi 0.136.3, uvicorn 0.48.0): phase4a2_probe.py passes python=sys.executable to ProbeBackend. The A2 venv (Python 3.11.16, Pillow 13.0.0, fastapi 0.141.1, uvicorn 0.52.4) was NOT used by the formal probe run."},
        "memorySnapshots": mem_ranges,
        "note": "Derived read-only from raw.json + background-generation-cost.json; performance-B/T/summary JSONs untouched (F-verified). B backend is intentionally not instrumented (hook_dir=None): all hook-derived fields for B are null = not observed, not zero. T hook fields are window observations (sample window ends at ready+0.2s); background generation continues after the window and is measured separately in background-generation-cost.json.",
        "cacheBudget": {"diskMaxBytes": max_bytes[0] if max_bytes else None, "observedMaxEntries": max(entries) if entries else None, "observedMaxBytes": max(bytes_) if bytes_ else None, "evictionsObservedSum": sum(evict) if evict else 0, "evictionsTriggered": bool(evict and any(x > 0 for x in evict)), "note": "Real-browser fixtures (8x2.43MB originals ~19.4MB; previews <=312,234B) are far below the 64MiB pool / 256MiB disk budgets; LRU eviction was NOT triggered in the real browser and is covered by targeted unit tests with injected small budgets."},
        "hookCoverage": {"T": {"formalSamples": len(t_formal), "hookAvailable": len(t_formal) - len(t_missing), "missing": t_missing, "note": "T backend is instrumented via runtime-only sitecustomize hook; one formal sample (B round 2) has hook available=false (stats.T.json read returned no data at that moment; likely a transient stats-file race during same-port backend restart). Its hook-derived fields are null and medians for hook-derived metrics in scenario B are over 2 observed samples, not 3."}, "B": {"formalSamples": len(b_formal), "hookAvailable": 0, "note": "B backend (5996e4a4) is intentionally not instrumented (no A2 preview modules); B hook-derived fields are null = not observed, not zero. B network/timing/decode evidence comes from real browser events."}},
        "sseAndCancelled": {"sseReconnects": sum((r.get("sseReconnects") or 0) for r in all_rows), "failedRequests": sum((r.get("failedRequests") or 0) for r in all_rows), "cancelledRequests": sum((r.get("cancelledRequests") or 0) for r in all_rows), "sseTeardownAbortsInCancelled": sse_aborts, "attachmentAbortsInCancelled": att_aborts, "note": "All aborted requests in raw abortedDetails are either /api/events SSE teardown aborts (net::ERR_ABORTED when the previous document is replaced by about:blank) or, in E, aborted /content?verify=1 requests during zoom tier switches. They are counted in cancelledRequests, not failedRequests. sseReconnects counts only non-aborted failed /api/events requests (0 in this run). failedDetails is empty in all samples."},
        "backgroundGeneration": bgc,
        "perScenario": per,
        "limitations": [
            "No per-sample system CPU / available-memory load samples exist in raw.json: the planned CPU>70% / available<4GiB invalidation rule was NOT instrumented in the formal run. valid=true covers functional checks only (images ready, failedRequests=0, boardWrites=0).",
            "T hook window ends at ready+0.2s; previewGenerationCount/generationDurationMsTotal/sourceReadBytes/digestReadBytes in formal rows are in-window observations, not full background-generation cost. Use backgroundGeneration (separate run) for full cost.",
            "peakConcurrentGenerations in performance-summary.json maps to peakConcurrentGenerationsFromProcess (process-lifetime generatePeak from hook, 1 for T); the in-window sampler peak is not populated (peaksInWindow sampleCount=0).",
            "B has no hook; B digest/source/generation fields are null (not zero).",
            "B-T round 2 hook is missing (available=false); hook-derived medians for scenario B are over 2 of 3 formal samples.",
            "E T round 1 has one verify response (1,017B) counted in sample total but outside the per-step windows (total verify 12 vs step sum 11); sample total is authoritative.",
            "E warm-up is asymmetric: T warms 512/256/128 previews via real HTTP outside timing; B has no preview endpoint/cache and no warm-up.",
            "Browser decode counts include one non-card page image (640x478 http) and are event counts, not pixels/bytes; use decodesMaxDimGt1024/decodesMaxDimLe1024, cover naturalWidth/Height and createImageBitmap outputs for decode-size evidence.",
            "Memory snapshots (JS heap, DOM nodes, backend process-tree RSS) exist in raw.json per sample but were not carried into the compact performance JSONs; RSS is process-tree sum, not exclusive app memory.",
            "Screenshots: 8 PNGs (B/T x normal, lite-zoomout, restored, detail-long); detail-long click did not open detail (detailInfo null; image visually identical to normal). No dedicated transparent/EXIF/long-portrait/text-lines/detail-original screenshots.",
            "D/F/G/H real-browser performance scenarios were not collected; only A-empty/A-ready/B/C/E (40 samples).",
        ],
    }
    out = Path(a.out) / "cache-lifecycle.json"; out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(out), "cacheBudget": doc["cacheBudget"], "hookCoverage": doc["hookCoverage"], "sseAndCancelled": doc["sseAndCancelled"]}, ensure_ascii=False)[:1600])
if __name__ == "__main__": main()
