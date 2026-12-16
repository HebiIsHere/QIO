import json, statistics, math, sys
from pathlib import Path

def quant(vals, q):
    if not vals: return None
    s = sorted(vals)
    return s[min(len(s)-1, max(0, math.ceil(q*len(s))-1))]

def stats(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    if not vals: return None
    s = sorted(vals)
    return {"n": len(s), "median": round(statistics.median(s), 2), "min": round(s[0], 2), "max": round(s[-1], 2), "p25": round(quant(s, .25), 2), "p75": round(quant(s, .75), 2), "p95": round(quant(s, .95), 2)}

def summarize_matrix(path):
    d = json.loads(Path(path).read_text(encoding="utf8"))
    out = {"meta": d.get("meta"), "warmups": len(d.get("warmups", [])), "errors": d.get("errors", []), "rows": []}
    for sc in sorted(set(x["scenario"] for x in d["samples"])):
        for ver in sorted(set(x["version"] for x in d["samples"] if x["scenario"] == sc)):
            rows = [x for x in d["samples"] if x["scenario"] == sc and x["version"] == ver and not x.get("warmup")]
            for action in ("dragCard", "dragGroup", "pan", "zoom"):
                vals = [x["actions"][action]["ms"] for x in rows if x.get("actions", {}).get(action, {}).get("ms") is not None]
                gaps = [x["actions"][action].get("maxMs") for x in rows if x.get("actions", {}).get(action, {}).get("maxMs") is not None]
                longs = [sum(1 for v in x["actions"][action].get("intervals", []) if v > 50) for x in rows if x.get("actions", {}).get(action, {}).get("intervals")]
                out["rows"].append({"scenario": sc, "version": ver, "action": action, "stats": stats(vals), "maxFrameGapMedian": round(statistics.median(gaps), 2) if gaps else None, "longTasksMedian": round(statistics.median(longs), 2) if longs else None})
            mounts = [x.get("mountResult", {}).get("mountStableMs") for x in rows if isinstance(x.get("mountResult", {}).get("mountStableMs"), (int, float))]
            out["rows"].append({"scenario": sc, "version": ver, "action": "mount", "stats": stats(mounts)})
    return out

if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else r"D:\qio-dev\QIO_Phase3A_Closeout\raw\performance\matrix-BT.json"
    s = summarize_matrix(p)
    print(json.dumps(s, ensure_ascii=False, indent=2))
