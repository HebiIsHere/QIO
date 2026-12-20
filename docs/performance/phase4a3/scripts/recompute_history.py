#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QIO 0.3.8 Phase 4A3: static, read-only recompute of historical Phase 4A comparison R1/R2/R3.

Python 3.10 standard library only. Reads an existing historical worktree; does not execute
historical scripts, launch a browser/backend/test, modify historical files or write raw data.
The output JSON contains hashes and relative evidence names, never machine-local absolute paths.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path

SCHEMA = "qio-phase4a3-history-recompute-v1"
HISTORY_LABEL = "perf/qio-038-phase4a-comparison@b821848f64bcdfd629bfdc9faf743543edacebd1"
A1_SHA = "5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f"
A2_SHA = "e96bb8c336c53ffaa3dcfeec5f5f144f9744de8f"
ROLES = ("A1", "A2")
SCHEDULE = (("S1", 3), ("S2", 3), ("S3", 2), ("S4", 3), ("S5", 1), ("S6", 3))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def raw_name(sc, i):
    return "S5-group.json" if sc == "S5" else "%s-r%d.json" % (sc, i)


def surface(s):
    if not isinstance(s, dict):
        return None
    return {k: s.get(k) for k in ("left", "top", "right", "bottom", "width", "height", "tx", "ty", "scale")}


def net_view(n):
    keys = ("fullContentReads", "fullContentBytes", "previewReads", "previewBytes", "previewPending",
            "verifyReads", "verifyBytes", "cancelledRequests", "failedRequests", "totalImageTransferBytes")
    return {k: n.get(k) for k in keys if k in n}


def iter_windows(rd):
    """All recorded network windows; S4 top-level network is a copy of settled.net."""
    for label, value in rd.get("steps", {}).items():
        if isinstance(value, dict) and isinstance(value.get("net"), dict):
            yield label, value["net"]
    for z in rd.get("steps", {}).get("zoomCycles", []) or []:
        if isinstance(z.get("netOut"), dict):
            yield "zoomCycle%d.netOut" % z.get("round"), z["netOut"]
        if isinstance(z.get("netIn"), dict):
            yield "zoomCycle%d.netIn" % z.get("round"), z["netIn"]
    for c in rd.get("cycles", []) or []:
        for key in ("netInitial", "netExit60", "net"):
            if isinstance(c.get(key), dict):
                yield "cycle%s.%s" % (c.get("cycle"), key), c[key]
        rn = (c.get("region") or {}).get("net")
        if isinstance(rn, dict):
            yield "cycle%s.region.net" % c.get("cycle"), rn


def main(argv=None):
    here = Path(__file__).resolve()
    default_doc = here.parents[4].parent / "qio-p4a-comparison" / "docs" / "performance" / "phase4a-comparison"
    default_out = here.parents[1] / "data" / "history-recompute.json"
    ap = argparse.ArgumentParser(description="只读复算 QIO Phase 4A 对比数据的 R1/R2/R3；只写 --out。")
    ap.add_argument("--history-doc-dir", default=None, help="历史副本 docs/performance/phase4a-comparison；默认兄弟 worktree qio-p4a-comparison。")
    ap.add_argument("--history-worktree", default=None, help="历史 worktree 根；与 --history-doc-dir 二选一。")
    ap.add_argument("--out", default=str(default_out), help="输出 JSON；默认 ../data/history-recompute.json。")
    ap.add_argument("--dry-run", action="store_true", help="只校验并打印摘要，不写文件。")
    args = ap.parse_args(argv)
    if args.history_doc_dir and args.history_worktree:
        ap.error("--history-doc-dir 与 --history-worktree 只能给一个")
    if args.history_doc_dir:
        doc = Path(args.history_doc_dir).resolve()
    elif args.history_worktree:
        doc = Path(args.history_worktree).resolve() / "docs" / "performance" / "phase4a-comparison"
    else:
        doc = default_doc.resolve()
    data_dir, scripts_dir = doc / "data", doc / "scripts"
    for p in (data_dir, scripts_dir, doc / "evidence" / "fixtures-S1S2.json", doc / "evidence" / "fixtures-S6.json"):
        if not p.exists():
            print("缺少历史资料；请用 --history-doc-dir 指向对比 worktree 的 docs/performance/phase4a-comparison。", file=sys.stderr)
            return 2

    # ---- Input hashes / identity ----
    raw = {}
    raw_inputs = []
    for role in ROLES:
        for sc, n in SCHEDULE:
            for i in range(1, n + 1):
                fn = raw_name(sc, i)
                p = data_dir / role / fn
                obj = read_json(p)
                if len(obj.get("rounds", [])) != 1:
                    raise ValueError("each delivered raw must contain one formal round: " + fn)
                raw[(role, sc, i)] = (fn, obj, obj["rounds"][0])
                raw_inputs.append({"path": "data/%s/%s" % (role, fn), "sha256": sha256_file(p), "bytes": p.stat().st_size})
    source_inputs = []
    for rel in ("REPORT.md", "independent-review.md", "evidence/fixtures-S1S2.json", "evidence/fixtures-S6.json",
                "scripts/_lead_run.py", "scripts/browser_session.py", "scripts/comparison_observer.py",
                "scripts/comparison_runtime.py", "scripts/analyze_formal.py", "scripts/build_summary.py"):
        p = doc / rel
        source_inputs.append({"path": rel, "sha256": sha256_file(p), "bytes": p.stat().st_size})
    roles_meta = {}
    for role in ROLES:
        files = [raw[(role, sc, i)][1] for sc, n in SCHEDULE for i in range(1, n + 1)]
        rounds = [raw[(role, sc, i)][2] for sc, n in SCHEDULE for i in range(1, n + 1)]
        roles_meta[role] = {
            "raw_files": len(files), "round_count": len(rounds),
            "baselines": sorted(set(f.get("baseline") for f in files)),
            "distTreeSha256": sorted(set((f.get("productionDist") or {}).get("distTreeSha256") for f in files)),
            "valid_rounds": sum(1 for r in rounds if r.get("valid") is True),
            "freshNoDerivedCacheOperatorCleared_values": sorted(set(str(f.get("freshNoDerivedCacheOperatorCleared")) for f in files)),
            "distinct_backend_pids": len(set(r.get("pid") for r in rounds)),
            "dataDirHash_values": sorted(set(str((r.get("boundary") or {}).get("dataDirHash")) for r in rounds)),
        }

    # ---- Fixture manifests ----
    ev12 = read_json(doc / "evidence" / "fixtures-S1S2.json")
    ev6 = read_json(doc / "evidence" / "fixtures-S6.json")
    fixtures = {}
    for ev in (ev12, ev6):
        for item in ev["items"]:
            if item["key"] in fixtures:
                raise ValueError("duplicate fixture key")
            fixtures[item["key"]] = item
    s3_keys = sorted(k for k in fixtures if k.startswith("s3-img-"))
    s1_keys_manifest = list(ev12["scenarios"]["S1"]["itemKeys"])
    s2_keys_manifest = list(ev12["scenarios"]["S2"]["itemKeys"])
    s6_keys = list(ev6["scenarios"]["S6"]["itemKeys"])
    s1_keys = [k for k in s1_keys_manifest if k.startswith("s1-img-")]
    s2_keys = [k for k in s2_keys_manifest if k.startswith("s2-img-")]
    if not (len(s3_keys) == 100 and len(s6_keys) == 8 and len(s1_keys) == 10 and len(s2_keys) == 50 and s6_keys == s3_keys[:8]):
        raise ValueError("fixture manifest shape differs from report expectations")

    def fbytes(key):
        return int(fixtures[key]["bytes"])

    def fsum(keys):
        return sum(fbytes(k) for k in keys)

    def prefix_sum(k):
        return fsum(s3_keys[:k])

    def prefix_matches(amount):
        return [k for k in range(1, len(s3_keys) + 1) if prefix_sum(k) == amount]

    ident_to_key = {(str(it["bytes"]), str(it["width"]), str(it["height"])): k for k, it in fixtures.items()}
    targets = {"S1": set(s1_keys), "S2": set(s2_keys), "S4": set(s2_keys), "S5": set(s2_keys), "S6": set(s6_keys), "S3": set(s3_keys)}
    s6_set = set(s6_keys)

    # ---- Build urlId -> fixture identity catalog from 200 preview response headers. ----
    url_sets = {}
    status200_total = 0
    status200_unmapped = 0
    for role in ROLES:
        for sc, n in SCHEDULE:
            for i in range(1, n + 1):
                rd = raw[(role, sc, i)][2]
                for _, net in iter_windows(rd):
                    for q in net.get("preview200Pairs", []):
                        if q.get("status") != 200:
                            continue
                        status200_total += 1
                        ident = (str(q.get("originalBytes") or ""), str(q.get("originalWidth") or ""), str(q.get("originalHeight") or ""))
                        key = ident_to_key.get(ident)
                        if key is None:
                            status200_unmapped += 1
                        else:
                            url_sets.setdefault(q.get("urlId"), set()).add(key)
    url_conflicts = sorted(u for u, keys in url_sets.items() if len(keys) != 1)
    url_to_key = {u: next(iter(keys)) for u, keys in url_sets.items() if len(keys) == 1}

    def pair_fixture(q):
        k = ident_to_key.get((str(q.get("originalBytes") or ""), str(q.get("originalWidth") or ""), str(q.get("originalHeight") or "")))
        if k is not None:
            return k
        u = q.get("urlId")
        return url_to_key.get(u) if u is not None else None

    def classify(q, sc):
        k = pair_fixture(q)
        if k is None:
            return "unknown", None
        if k in targets[sc]:
            return "target", k
        if k in s6_set:
            return "S6_extra", k
        return "other_non_target", k

    def preview_breakdown(net, sc):
        out = {}
        for q in net.get("preview200Pairs", []):
            status = str(q.get("status"))
            origin, key = classify(q, sc)
            tier = str(q.get("tier"))
            bucket = out.setdefault(status, {}).setdefault(origin, {}).setdefault(tier, {"count": 0, "bytes": 0})
            bucket["count"] += 1
            bucket["bytes"] += int(q.get("bytes") or 0)
        return out

    def preview_summary(net, sc):
        return {"rawReads200": net.get("previewReads"), "rawBytes200": net.get("previewBytes"),
                "rawPending202": net.get("previewPending"), "by_status_origin_tier": preview_breakdown(net, sc)}

    def window(role, sc, i, label):
        return dict(iter_windows(raw[(role, sc, i)][2])).get(label)

    # ---- R1: full-content attribution by exact byte arithmetic against manifests ----
    def full_attribution(sc_targets):
        rows = []
        for role in ROLES:
            for sc, n in SCHEDULE:
                for i in range(1, n + 1):
                    rd = raw[(role, sc, i)][2]
                    for label, net in iter_windows(rd):
                        rb, rr = net.get("fullContentBytes") or 0, net.get("fullContentReads") or 0
                        if rb == 0:
                            continue
                        if sc in ("S1", "S2", "S4", "S5"):
                            native_keys = s1_keys if sc == "S1" else s2_keys
                            base_b, base_r = fsum(native_keys), len(native_keys)
                        elif sc == "S6":
                            native_keys = s6_keys
                            base_b, base_r = fsum(native_keys), len(native_keys)
                        else:  # S3: no assumed native subset; just record prefix sums if the full-round total is a prefix
                            native_keys = s3_keys
                            base_b, base_r = fsum(native_keys), len(native_keys)
                        extra_b, extra_r = rb - base_b, rr - base_r
                        matches = prefix_matches(extra_b) if extra_b > 0 else []
                        rows.append({
                            "raw": "%s/%s" % (role, raw_name(sc, i)), "role": role, "scenario": sc, "round": i, "window": label,
                            "fullContentReads": rr, "fullContentBytes": rb, "target_total_images": base_r, "target_total_bytes": base_b,
                            "excess_vs_target_total_reads": extra_r, "excess_vs_target_total_bytes": extra_b,
                            "s6_keys_in_order_matching_excess_bytes": [s6_keys[k - 1] for k in matches],
                            "s6_prefix_len_matching_excess_bytes": matches, "excess_count_matches_prefix": extra_r in matches if matches else extra_r == 0,
                            "matches_S6_prefix_exactly": bool(matches and extra_r in matches),
                        })
        return rows

    full_rows = full_attribution(targets)
    s1_r1 = {}
    def getrow(raw_label, win, role):
        return next(r for r in raw_rows if r["raw"] == raw_label and r["window"] == win and r["role"] == role)

    raw_rows = full_rows

    # Explicit headline values.
    def full(role, sc, i, label):
        n = window(role, sc, i, label)
        return {"reads": n.get("fullContentReads"), "bytes": n.get("fullContentBytes")}

    s1_r1 = {
        "A1_S1_r1_initial": full("A1", "S1", 1, "initial"),
        "A2_S1_r1_initial": full("A2", "S1", 1, "initial"),
        "A1_S1_r1_reenter": full("A1", "S1", 1, "reenter"),
        "A2_S1_r1_reenter": full("A2", "S1", 1, "reenter"),
        "A1_S6_r1_initial": full("A1", "S6", 1, "initial"),
        "A2_S6_r1_initial": full("A2", "S6", 1, "initial"),
        "A1_S6_r1_reenter": full("A1", "S6", 1, "reenter"),
        "A2_S6_r1_reenter": full("A2", "S6", 1, "reenter"),
    }
    s1_r1["A2_minus_A1_S1_r1_initial_reads"] = s1_r1["A2_S1_r1_initial"]["reads"] - s1_r1["A1_S1_r1_initial"]["reads"]
    s1_r1["A2_minus_A1_S1_r1_initial_bytes"] = s1_r1["A2_S1_r1_initial"]["bytes"] - s1_r1["A1_S1_r1_initial"]["bytes"]
    s1_r1["A2_excess_over_A1_S6_r1_initial"] = {"reads": s1_r1["A2_S1_r1_initial"]["reads"] - s1_r1["A1_S6_r1_initial"]["reads"],
                                                  "bytes": s1_r1["A2_S1_r1_initial"]["bytes"] - s1_r1["A1_S6_r1_initial"]["bytes"]}
    s1_r1["diff_equals_A2_S6_r1_initial"] = s1_r1["A2_minus_A1_S1_r1_initial_bytes"] == s1_r1["A2_S6_r1_initial"]["bytes"]
    s1_r1["diff_equals_S3_first5_fixture_bytes"] = s1_r1["A2_minus_A1_S1_r1_initial_bytes"] == prefix_sum(5)
    s1_r1["S6_first8_fixture_bytes"] = fsum(s6_keys)

    # ---- R2 ----
    r2 = {"rounds": {}, "separate_S4_return_control": {}}
    for role in ROLES:
        for i in (1, 2):
            rd = raw[(role, "S3", i)][2]
            st = rd["steps"]
            init = st["initial"]
            init_s = surface(init["mem"]["surface"])
            init_ids = list((init.get("timing", {}).get("browser", {}).get("latest") or {}).keys())
            regions = []
            for k in range(5):
                v = st["region%d" % k]
                regions.append({"region": k, "before_surface": surface(v["before"]), "after_surface": surface(v["after"]),
                                "pan_targetTy": v["pan"]["targetTy"], "pan_recorded_ty": v["pan"]["ty"], "pan_drags": v["pan"]["drags"],
                                "visibleImageIds": v["visibleImageIds"], "imageReady_ok": v["imageReady"].get("ok"), "imageReady_pending": v["imageReady"].get("pending")})
            rr = st["regionReturn"]
            zr = st["zoomRestore100"]
            ready = zr["ready"]
            zr_surface = surface(zr["mem"]["surface"])
            ra_surface = surface(st["returnAfterRestore"]["surface"])
            latest = ready.get("latest") or {}
            pending = {}
            for cid in ready.get("pending", []):
                info = latest.get(cid) or {}
                img = info.get("img") or {}
                pending[cid] = {"ok": info.get("ok"), "img_present": img.get("present"), "complete": img.get("complete"),
                                "naturalWidth": img.get("naturalWidth"), "naturalHeight": img.get("naturalHeight"), "img_visible": img.get("visible"),
                                "viewportVisibleFraction": round(info.get("viewportVisibleFraction") or 0, 8),
                                "viewportVisibleArea": round(info.get("viewportVisibleArea") or 0, 4)}
            expected = list(zr["expectedVisibleAfterRestore"])
            z50, z29 = st["zoom50"], st["zoom29"]
            r2["rounds"]["%s/S3-r%d" % (role, i)] = {
                "raw": "%s/%s" % (role, raw_name("S3", i)), "timings": rd.get("timings"), "valid": rd.get("valid"), "invalidReasons": rd.get("invalidReasons"),
                "initial": {"surface": init_s, "visible_ids": init_ids, "visible_count": len(init_ids)},
                "regions": regions,
                "regionReturn": {"surface": surface(rr["surface"]), "initialSurface": surface(rr.get("initialSurface")),
                                 "actualTy_recorded": rr.get("actualTy"), "region3_after_ty": (st.get("region3", {}).get("after") or {}).get("ty"),
                                 "actualTy_equals_stale_region3_after_ty": rr.get("actualTy") == (st.get("region3", {}).get("after") or {}).get("ty"),
                                 "surface_ty_equals_region4_after_ty": (rr["surface"] or {}).get("ty") == (regions[4]["after_surface"] or {}).get("ty"),
                                 "net": net_view(rr.get("net") or {})},
                "zoom50": {"zoom": z50.get("zoom"), "surface": surface(z50.get("surface")), "net": net_view(z50.get("net") or {})},
                "zoom29": {"zoom": z29.get("zoom"), "surface": surface(z29.get("surface")), "net": net_view(z29.get("net") or {})},
                "zoomRestore50Path": "zoom_to(.5) then zoom_to(.29) then zoom_to(1.0); all are wheel gestures, not timed restore.",
                "zoomRestore100": {"readyMs_recorded": zr.get("readyMs"), "readyMs_includes": "from tzi immediately before zoom_to(1.0) until wait_ready returns: includes wheel zoom-in, probe polling until timeout, and its confirmation frames. It is a timeout return, NOT a measured restore duration.",
                                    "zoomReturnObject": zr.get("zoom"), "ready_ok": ready.get("ok"), "ready_pending": ready.get("pending"), "ready_checks": ready.get("checks"),
                                    "probe_started_perfnow": ready.get("started"), "ready_allComplete": ready.get("allComplete"), "expectedVisibleAfterRestore": expected,
                                    "expected_count": len(expected), "surface_from_mem_snapshot": zr_surface, "latest_count": len(latest),
                                    "latest_ok_count": sum(1 for v in latest.values() if v.get("ok") is True), "latest_all_ok": bool(latest) and all(v.get("ok") is True for v in latest.values()),
                                    "pending_cards_detail": pending, "net": net_view(zr.get("net") or {})},
                "returnAfterRestore": {"surface": ra_surface, "visible_field_first12_dom_ids_not_viewport_filter": st["returnAfterRestore"].get("visible"), "net": net_view(st["returnAfterRestore"].get("net") or {})},
                "derived_checks": {"initial_ty": init_s.get("ty"), "ty_after_region4": regions[4]["after_surface"].get("ty"),
                                   "ty_after_regionReturn": (rr["surface"] or {}).get("ty"), "ty_at_zoomRestore100_snapshot": zr_surface.get("ty"),
                                   "ty_at_returnAfterRestore_snapshot": ra_surface.get("ty"), "scale_at_zoomRestore100_snapshot": zr_surface.get("scale"),
                                   "tx_initial": init_s.get("tx"), "tx_at_zoomRestore100_snapshot": zr_surface.get("tx"),
                                   "original_position_restored_at_zoomRestore100": bool(zr_surface.get("scale") == 1 and abs((zr_surface.get("ty") or 0) - (init_s.get("ty") or 0)) < 0.01 and abs((zr_surface.get("tx") or 0) - (init_s.get("tx") or 0)) < 0.01),
                                   "returnAfterRestore_same_as_zoomRestore100": zr_surface.get("ty") == ra_surface.get("ty") and zr_surface.get("tx") == ra_surface.get("tx") and zr_surface.get("scale") == ra_surface.get("scale"),
                                   "restore_exchanged_original_first16_for_17_to32_set": set(expected) == set(regions[4]["visibleImageIds"]),
                                   "expected_equals_region4_visible_order": expected == regions[4]["visibleImageIds"],
                                   "expected_equals_latest_order": expected == list(latest.keys()), "expected_equals_initial_set": set(expected) == set(init_ids),
                                   "expected_initial_overlap_count": len(set(expected) & set(init_ids)),
                                   "latest_all_ok_but_probe_ok_false": bool(latest) and all(v.get("ok") is True for v in latest.values()) and not ready.get("ok")}}
    r2["timeout_values_ms"] = {role: [r2["rounds"][("%s/S3-r%d" % (role, i))]["zoomRestore100"]["readyMs_recorded"] for i in (1, 2)] for role in ROLES}
    for role in ROLES:
        r2["timeout_values_ms"][role + "_median"] = round(statistics.median(r2["timeout_values_ms"][role]), 3)
    r2["timeout_values_ms"]["all_range"] = [min(r2["timeout_values_ms"]["A1"] + r2["timeout_values_ms"]["A2"]), max(r2["timeout_values_ms"]["A1"] + r2["timeout_values_ms"]["A2"])]
    for role in ROLES:
        for i in (1, 2, 3):
            s4 = (raw[(role, "S4", i)][2].get("steps") or {}).get("S4") or {}
            r2["separate_S4_return_control"]["%s/S4-r%d" % (role, i)] = {"viewRestoredWithinPx": s4.get("viewRestoredWithinPx"), "returnAttemptMs": s4.get("returnAttemptMs"),
                                                                           "returnSurface_ty": (s4.get("returnSurface") or {}).get("ty"), "returnSurface_scale": (s4.get("returnSurface") or {}).get("scale")}

    # ---- R3 ----
    r3 = {"raw_retention": {}, "per_round": [], "aggregates": {}}
    for role in ROLES:
        for i in (1, 2, 3):
            fn, obj, rd = raw[(role, "S4", i)]
            fr = rd["steps"]["S4"]["frames"]
            denom = fr.get("samples")
            count_raw = fr.get("over33_3")
            r3["raw_retention"]["%s/%s" % (role, fn)] = {
                "frames_keys": sorted(fr.keys()), "numeric_raw_over32_field_present": "over32" in fr, "numeric_true_over33_3_field_present": False,
                "per_frame_gap_array_present": any(k in fr for k in ("gaps", "rAF", "rafDts", "frameGaps")),
                "rawJobKeys_names_only_mentions_over33_3": "over33_3" in (fr.get("rawJobKeys") or []), "rawJobKeys_names_only_mentions_over32": "over32" in (fr.get("rawJobKeys") or []),
                "rawJobKeys_are_names_not_values": True,
            }
            r3["per_round"].append({"raw": "%s/%s" % (role, fn), "role": role, "round": i, "denominator_positive_gaps": denom,
                                    "stored_field_over33_3_value": count_raw, "stored_field_over33_3Ratio": fr.get("over33_3Ratio"),
                                    "actual_threshold": ">32 ms (code wrote job.over32 into field over33_3)", "recomputed_ratio": round(count_raw / denom, 8), "recomputed_percent": round(count_raw / denom * 100.0, 5),
                                    "raw_ratio_matches_count_over_denominator": abs((fr.get("over33_3Ratio") or 0) - count_raw / denom) <= 0.0000051,
                                    "unaffected_over50": fr.get("over50"), "unaffected_over50Ratio": fr.get("over50Ratio"), "unaffected_over100": fr.get("over100"),
                                    "unaffected_maxMs": fr.get("maxMs"), "medianMs": fr.get("medianMs"), "p95Ms": fr.get("p95Ms"), "p99Ms": fr.get("p99Ms")})
    for role in ROLES:
        rows = [x for x in r3["per_round"] if x["role"] == role]
        counts = [x["stored_field_over33_3_value"] for x in rows]
        ratios = [x["recomputed_ratio"] for x in rows]
        r3["aggregates"][role] = {"counts_by_round": counts, "median_count": statistics.median(counts), "ratios_by_round": ratios, "median_ratio": round(statistics.median(ratios), 8),
                                   "median_ratio_percent": round(statistics.median(ratios) * 100, 5), "pooled_count": sum(counts), "pooled_denominator_positive_gaps": sum(x["denominator_positive_gaps"] for x in rows),
                                   "pooled_ratio_percent": round(sum(counts) / sum(x["denominator_positive_gaps"] for x in rows) * 100, 5)}
    a1, a2 = r3["aggregates"]["A1"], r3["aggregates"]["A2"]
    r3["comparison"] = {"median_count_delta_A2_minus_A1": a2["median_count"] - a1["median_count"], "median_count_relative_percent": round((a2["median_count"] - a1["median_count"]) / a1["median_count"] * 100, 4),
                        "median_ratio_relative_percent": round((a2["median_ratio"] - a1["median_ratio"]) / a1["median_ratio"] * 100, 4), "direction": "A2 worse (higher) than A1 under actual stored >32 ms threshold",
                        "true_over33_3_historical": "UNVERIFIED: per-frame gaps and true >33.3 counts were computed in page but not retained in historical delivered raw JSON"}
    r3["affected"] = {"samples": [x["raw"] for x in r3["per_round"]], "derived_fields": ["results-summary.json: scenarios.S4.{A1,A2}.rounds[].frames.over33_3", "results-summary.json: ...frames.over33_3Ratio", "results-summary.json: ...frameMedians.over33_3", "results-summary.json: ...frameMedians.over33_3Ratio"],
                       "unaffected_metrics": ["medianMs", "p95Ms", "p99Ms", "maxMs", "over50", "over100", "longTasks"], "reported_threshold_label": ">33.3 ms", "actual_threshold_label": ">32 ms"}
    r3["recommended_current_round"] = {"primary": "rAF adjacent gap strictly > 33.3 ms; denominator positive inter-frame gaps inside predeclared gesture window; n and per-round values retained",
                                        "historical_use": "For S4 historical percentage only call it >32 ms and mark true >33.3 ms UNVERIFIED; never merge with 4A3 >33.3 ms proportions",
                                        "instrumentation": "retain per-frame positive gaps (or both separately computed over32 and over33_3 numeric counts); never alias legacy over33_3 to over32"}

    # ---- R2/R3 code anchors: substrings searched in static files; no execution ----
    def anchor(rel, needles):
        lines = (doc / rel).read_text(encoding="utf-8").splitlines()
        return {needle: [n for n, line in enumerate(lines, 1) if needle in line] for needle in needles}

    code = {
        "scripts/_lead_run.py": anchor("scripts/_lead_run.py", ["def target_board", "if bid.startswith('tb_')", "def state_seq", "def write_state", "def upload_all", "if cache.exists():",
                                                                  "def pan_to_ty", "max_drags=12", "delta=desired-cur", "steps.append(br.surface().get('ty'))", "def zoom_to", "pan_to_ty(br,target_ty)",
                                                                  "zoomRestore100", "returnAfterRestore", "out['frames']={'samples':job.get('gaps')", "'over33_3':job.get('over32')", "per-frame timestamps", "viewRestoredWithinPx"]),
        "scripts/browser_session.py": anchor("scripts/browser_session.py", ["over33_3:j.rAF", "over32:j.rAF", "samples:j.rAF.length", "gaps:a.length", "def summary(self, events", "if path.endswith('/content')", "def kind_for", "self.context = self.browser.new_context", "self.page.on('request', on_request)"]),
        "scripts/analyze_formal.py": anchor("scripts/analyze_formal.py", ["'frames','longTasks'", "'preview200Pairs'", "compact_net(nt)", "def compact_net", "'samples':job"]),
        "scripts/build_summary.py": anchor("scripts/build_summary.py", ["'over33_3'", "'frameMedians'"]),
        "scripts/comparison_runtime.py": anchor("scripts/comparison_runtime.py", ["QIO_DATA_DIR", "data_dir=data_dir", "def restart", "self.data = Path"]),
        "scripts/comparison_observer.py": anchor("scripts/comparison_observer.py", ["p.longFrames32++", "if (dt > 32)", "S.stopPerf"]),
    }

    # ---- R1 structured audit tables ----
    r1 = {"fixture_denominators": {"S1_images": {"keys": s1_keys, "count": len(s1_keys), "bytes": fsum(s1_keys)},
                                    "S2_images": {"count": len(s2_keys), "bytes": fsum(s2_keys)},
                                    "S2_initial20": {"count": 20, "bytes": fsum(s2_keys[:20])}, "S2_region0_next20": {"bytes": fsum(s2_keys[20:40])}, "S2_region1_last10": {"bytes": fsum(s2_keys[40:50])},
                                    "S6_target": {"keys": s6_keys, "count": len(s6_keys), "bytes": fsum(s6_keys), "equals_S3_first8": True}, "S3_all": {"count": len(s3_keys), "bytes": fsum(s3_keys)},
                                    "S3_prefix_sums": [{"count": k, "bytes": prefix_sum(k)} for k in range(1, 9)]},
          "S1_r1_bytes": s1_r1, "identity_catalog": {"status200_pairs_scanned": status200_total, "status200_pairs_unmapped": status200_unmapped, "unique_url_ids_mapped": len(url_to_key), "conflicts": url_conflicts},
          "full_content_attribution": full_rows, "S1_windows": {}, "S2_windows": {}, "S4_windows": {}, "S5_cycles": {}, "S6_windows": {},
          "object_url_counters_initial": {}}
    for i in (1, 2, 3):
        r1["S1_windows"]["r%d" % i] = {role: {label: preview_summary(window(role, "S1", i, label), "S1") for label in ("initial", "reenter")} for role in ROLES}
        r1["S2_windows"]["r%d" % i] = {role: {label: preview_summary(window(role, "S2", i, label), "S2") for label in ("initial", "settled")} for role in ROLES}
        r1["S4_windows"]["r%d" % i] = {role: {label: preview_summary(window(role, "S4", i, label), "S4") for label in ("initial", "settled")} for role in ROLES}
        r1["S6_windows"]["r%d" % i] = {role: {label: preview_summary(window(role, "S6", i, label), "S6") for label in ("initial", "reenter")} for role in ROLES}
    for role in ROLES:
        rd5 = raw[(role, "S5", 1)][2]
        r1["S5_cycles"][role] = [{"cycle": c["cycle"], "browserReadyMs": c.get("browserReadyMs"), "initial": preview_summary(c["netInitial"], "S5"), "region": preview_summary(c["region"]["net"], "S5"), "cycle_cumulative": preview_summary(c["net"], "S5"),
                                   "afterDwell_testedRssBytes": c["afterDwell"]["resource"].get("testedRssBytes"), "afterDwell_testedCpuPct": c["afterDwell"]["resource"].get("testedCpuPct")} for c in rd5["cycles"]]
    for role in ("A1", "A2"):
        for sc, i in (("S1", 1), ("S1", 2), ("S1", 3), ("S2", 1), ("S2", 2), ("S2", 3), ("S4", 1), ("S4", 2), ("S4", 3)):
            rd = raw[(role, sc, i)][2]
            ou = (((rd["steps"].get("initial") or {}).get("mem") or {}).get("pageMemory") or {}).get("objectUrls") or {}
            r1["object_url_counters_initial"][("%s/%s.initial" % (role, raw_name(sc, i)))] = {k: ou.get(k) for k in ("created", "revoked", "active", "createdBytes", "activeBytes") if k in ou}
    for i in range(1, 6):
        ou = (((raw[("A2", "S5", 1)][2]["cycles"][i - 1].get("initial") or {}).get("pageMemory") or {}).get("objectUrls") or {})
        r1["object_url_counters_initial"]["A2/S5-group.cycle%d.initial" % i] = {k: ou.get(k) for k in ("created", "revoked", "active", "createdBytes", "activeBytes") if k in ou}
    r1["origin_assessment"] = {"confirmed": ["Extra S1/S2/S4/S5-round resources identify to S6 attachments (the first eight S3 images): same urlId from 200 preview headers, same original width/height/bytes; S1 reenter actually downloaded 7/8 (r1) or 8/8 (r2/r3) of them.",
                                               "Extra full reads in A2 S1 initial equal S3 first 5/5/4 full image bytes; extra full reads in A2 S2 initial equal S3 first 6/5/5; client pageMemory.objectUrls also counts created/revoked extra large JPEG blobs alongside only 10 or 20 target cards.",
                                               "A1 with identical fixture definitions is clean in S1/S2/S4/S5. A2 S1/S2 rounds report fresh/empty derived-cache boundary and distinct backend PIDs; hence a previous scenario in-flight tail on the same process is insufficient as explanation."],
                                    "ruled_out_as_sole_explanation": ["not a static fixture definition error (A1 clean, unique fixture bytes)", "not merely a monitor attribution error (A2 page-side object URLs and HTTP 200 preview headers carry the extra resources)",
                                                                       "not same-connection previous-round in-flight tail (new backend PID/port per round, cacheBefore entries=0 on S1/S2; extra also seen on first window)"],
                                    "not_proven": ["exact mechanism among persisted database/board/harness state or wrong opened board versus A2 app cross-board behavior. Raw omits request URLs with attachment ids, actual opened board/topic ids, board read-back, per-request events (events=[]). target_board picks first board id starting tb_, else first returned; write_state only checks HTTP success, does not read back or compare opened board. Same per-role data dir is reused with no reset. No database residue is therefore assumed as fact or excluded."],
                                    "verdict": "Observed S6 attachment mixing in A2 rounds is established by raw evidence; mechanism is HYPOTHESIS/insufficient evidence, not a confirmed product defect or a confirmed fixture-only error."}

    output = {"schema": SCHEMA, "scope": {"history_label": HISTORY_LABEL, "fixed_hashes": {"A1": A1_SHA, "A2": A2_SHA},
                            "method": "Python 3.10 stdlib static reads and deterministic arithmetic; no browser/backend/test/build, no write to historical files or raw data."},
              "inputs": {"raw_files": raw_inputs, "source_files": source_inputs}, "identity": roles_meta, "r1": r1, "r2": r2, "r3": r3, "static_code_anchors": code}
    text = json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    summary = {"schema": SCHEMA, "rawFiles": len(raw_inputs), "identity": roles_meta, "r1_S1_r1_bytes": s1_r1,
               "r1_contaminated_raw_prefix_matches": [{"raw": r["raw"], "window": r["window"], "excessBytes": r["excess_vs_target_total_bytes"], "excessReads": r["excess_vs_target_total_reads"], "matches": r["matches_S6_prefix_exactly"]} for r in full_rows if r["matches_S6_prefix_exactly"]],
               "r2_timeout_values_ms": r2["timeout_values_ms"], "r3_aggregates": r3["aggregates"], "r3_comparison": r3["comparison"],
               "bytesWritten": 0 if args.dry_run else len(text.encode("utf-8"))}
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    if not args.dry_run:
        out = Path(args.out).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
