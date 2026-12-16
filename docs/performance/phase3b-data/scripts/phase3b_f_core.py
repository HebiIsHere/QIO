# -*- coding: utf-8 -*-
"""Independent pure measurement math for Agent F Phase 3B. No QIO imports/reads from production renderer.

World visibility uses the raw dataset + independently derived visible world box. All mojibake-free ASCII UI.
"""
from __future__ import annotations
import hashlib, math, re, statistics, sys
from pathlib import Path

REQUIRED_VALID = 10

def parse_transform(text):
    """Read CSS matrix(...) transform; fail on absent/scale-degenerate matrices rather than guess."""
    m = re.fullmatch(r"\s*matrix\(([^)]+)\)\s*", str(text or ""))
    if not m:
        raise ValueError("not a 2D matrix: %r" % (text,))
    p = [float(x) for x in m.group(1).split(",")]
    if len(p) != 6 or not all(math.isfinite(x) for x in p):
        raise ValueError("bad matrix values: %r" % (text,))
    if p[1] != 0 or p[2] != 0 or p[0] <= 0 or abs(p[0] - p[3]) > 1e-6:
        raise ValueError("not expected translate+scale: %r" % (text,))
    return {"scale": p[0], "tx": p[4], "ty": p[5]}

def world_view(vp_width, vp_height, transform):
    """Independent world box of a translate(tx,ty) scale(s) layer with origin 0 0 and viewport rect."""
    b = parse_transform(transform) if isinstance(transform, str) else dict(transform)
    s = float(b["scale"]); tx = float(b["tx"]); ty = float(b["ty"])
    if not (vp_width > 0 and vp_height > 0 and s > 0 and all(map(math.isfinite, (tx, ty, vp_width, vp_height)))):
        raise ValueError("invalid viewport/transform")
    return {"left": -tx / s, "top": -ty / s, "width": vp_width / s, "height": vp_height / s, "scale": s,
            "vpWidth": float(vp_width), "vpHeight": float(vp_height)}

def _finite_positive(*xs):
    return all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in xs)

def positive_area_intersects(card, view):
    """Raw world rectangle vs world view with strictly positive area. Invalid cards excluded from visible."""
    x, y, w, h = (card.get(k) for k in ("x", "y", "w", "h"))
    if not _finite_positive(x, y, w, h) or w <= 0 or h <= 0:
        return False
    left = max(x, view["left"]); right = min(x + w, view["left"] + view["width"])
    top = max(y, view["top"]); bottom = min(y + h, view["top"] + view["height"])
    return right > left and bottom > top

def expected_visible_ids(cards, view):
    """Return ids in input order, deduplicated by first occurrence. No renderer plan consulted, no quota."""
    seen = set(); out = []
    for c in cards:
        cid = c.get("id")
        if cid not in seen and positive_area_intersects(c, view):
            seen.add(cid); out.append(cid)
    return out

def expected_mount_candidates(cards, view, buffer_px=0.0):
    """Geometric lower bound only (not a hard correctness gate): expanded view intersects; used for buffered attribution."""
    s = float(view["scale"])
    if not (s > 0 and math.isfinite(s) and buffer_px >= 0): raise ValueError("bad scale/buffer")
    inflated = {"left": view["left"] - buffer_px / s, "top": view["top"] - buffer_px / s,
                "width": view["width"] + 2 * buffer_px / s, "height": view["height"] + 2 * buffer_px / s}
    return expected_visible_ids(cards, inflated)

def _unique_counts(items):
    seen = set(); dup = []; order = []
    for x in items:
        if x in seen: dup.append(x)
        else: seen.add(x); order.append(x)
    return order, seen, dup

def evaluate_render_accounting(cards, view, full_ids, lightweight_ids, below_or_unknown_candidates=()):
    """Accounting, never requiring all cards mounted nor full===expected.

    Cards intersect expectedVisible=raw dataset+world view. actualVisible=(unique full U unique lite) restricted to expected.
    Geometry is measured by screenshot/pixel sampling separately. This function reports DOM/Canvas-record union
    signals and missing; below_or_unknown_candidates is a supplementary indicator measurement (not authority).
    """
    expected = expected_visible_ids(cards, view)
    exp_set = set(expected); known = {c.get("id") for c in cards}
    full, fset, fdup = _unique_counts(list(full_ids)); lite, lset, ldup = _unique_counts(list(lightweight_ids))
    union = fset | lset
    actual = [cid for cid in expected if cid in union]   # input/raw order
    missing = [cid for cid in expected if cid not in union]
    extra = [cid for cid in full + lite if cid not in known]
    unknown_dupes = []
    for x in list(full_ids) + list(lightweight_ids):
        if x not in known and x not in unknown_dupes: unknown_dupes.append(x)
    buffered_not_below = [cid for cid in expected if cid in union and cid in set(below_or_unknown_candidates)]
    below = list(dict.fromkeys(below_or_unknown_candidates))
    unexpected = [cid for cid in full + lite if cid not in exp_set and cid in set(below)]
    return {"total": len(cards), "expectedVisible": len(expected), "actualVisible": len(actual), "expectedVisibleIds": expected,
            "actualVisibleIds": actual, "fullMounted": len(fset), "lightweightPainted": len(lset),
            "buffered": len(union - exp_set), "missing": missing, "fullDuplicateCount": len(fdup),
            "lightweightDuplicateCount": len(ldup), "duplicateCount": len(fdup) + len(ldup), "fullDuplicateIds": fdup,
            "lightweightDuplicateIds": ldup, "fullLiteOverlap": sorted(fset & lset),
            "unknownIds": unknown_dupes, "unexpectedRendered": unexpected,
            "belowSignalCount": len(below), "belowSignalRendered": [cid for cid in below if cid in union],
            "coverageComplete": not missing and not extra, "disjoint": not (fset & lset),
            "hasDuplicates": bool(fdup or ldup), "viewUsed": dict(view)}

def percentile(values, p):
    s = sorted(float(x) for x in values)
    if not s: return None
    if len(s) == 1: return s[0]
    k = (len(s) - 1) * p; f = int(math.floor(k)); c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)

def summarize_values(values, prefixes=("p25", "p75", "p95")):
    vals = [float(x) for x in values if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]
    n = len(vals)
    if not n: return {"n": 0, "median": None, "min": None, "max": None, "mean": None, "stdev": None}
    out = {"n": n, "median": round(statistics.median(vals), 6), "min": round(min(vals), 6), "max": round(max(vals), 6),
           "mean": round(sum(vals) / n, 6), "stdev": round(statistics.stdev(vals), 6) if n > 1 else 0.0}
    for pref in prefixes:
        try: p = float(pref[1:]) / 100.0
        except Exception: continue
        out[pref] = round(percentile(vals, p), 6)
    return out

def compare_medians(baseline, target, label="", threshold=0.10, required=REQUIRED_VALID):
    """Descriptive paired-run comparison. Never suppress suspect target regression as noise.

    T>baseline noise+10% -> suspect_regression, request extension to at least 20 valid unless already >=20.
    Under 10 valid per side -> insufficient_valid. Otherwise within_noise (not a universal PASS).
    """
    b = [float(x) for x in baseline if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]
    t = [float(x) for x in target if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]
    sb = summarize_values(b); st = summarize_values(t)
    ratio = (statistics.median(t) / statistics.median(b)) if len(b) and len(t) and statistics.median(b) != 0 else None
    out = {"label": label, "baseline": sb, "target": st, "ratioTtoB": round(ratio, 6) if ratio is not None else None,
           "threshold": threshold, "requiredPerSample": required}
    if len(b) < required or len(t) < required:
        out["verdict"] = "insufficient_valid"; out["extendTo20"] = False; return out
    # baseline spread gives a conservative denominator for the noise threshold; absolute 10% floor is preserved.
    rel_noise = (sb["stdev"] / abs(sb["median"])) if sb["median"] else 0.0
    out["baselineRelativeStdev"] = round(rel_noise, 6)
    if ratio is not None and ratio > 1.0 + max(threshold, rel_noise):
        out["verdict"] = "suspect_regression"; out["extendTo20"] = len(b) < 20 or len(t) < 20; return out
    out["verdict"] = "within_noise"; out["extendTo20"] = False; return out

def delta_accounting(before, after, prefixes=()):
    if before is None or after is None: return None
    if isinstance(before, dict) or isinstance(after, dict):
        b = before or {}; a = after or {}; out = {}
        for k in sorted(set(b) | set(a)):
            if k in b and k in a and isinstance(b[k], (int, float)) and isinstance(a[k], (int, float)):
                out[k] = round(a[k] - b[k], 6)
        return out
    return round(float(after) - float(before), 6)

def recursive_file_hashes(root):
    root = Path(root); out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file(): out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out

def tree_manifest(root):
    """Directory content hash without trusting any supplied manifest. Formula: path + NUL + hex + newline, UTF-8."""
    files = recursive_file_hashes(root); h = hashlib.sha256(); total = 0
    for rel, digest in sorted(files.items()):
        p = Path(root) / rel; total += p.stat().st_size
        h.update(rel.encode("utf-8") + b"\0" + digest.encode("ascii") + b"\n")
    return {"count": len(files), "bytes": total, "sha256": h.hexdigest(), "files": files}

def verify_artifact(path, expected_sha256):
    p = Path(path); actual = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    return {"ok": actual is not None and actual == str(expected_sha256).lower(), "path": str(p), "bytes": p.stat().st_size if p.is_file() else None,
            "actualSha256": actual, "expectedSha256": str(expected_sha256).lower()}
