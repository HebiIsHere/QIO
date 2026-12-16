#!/usr/bin/env python3
"""Independent acceptance verifier for QIO 0.3.8 Phase 3A final acceptance.

This script deliberately re-reads raw records and recomputes statistics instead of
trusting summary fields. It is stdlib-only and can be run from the repository root:

    python docs/performance/phase3a-data/final/verify_acceptance.py \
        --acceptance-root D:/qio-dev/QIO_Phase3A_Final_Acceptance

Exit code 0 means every required check passed. Any missing raw file or failed
assertion is reported and makes the script exit non-zero.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import struct
import sys
from collections import defaultdict
from pathlib import Path

EXPECTED_SHA = {
    "qio-B.exe": "E032651A3D0FED29B401D612DE17491208CDB7735416F3A1598CA7CA3D3BFEDF",
    "qio-T.exe": "8FFC5A523DF9011B62BC2B5D120254C45B8BC2D9EA1DB2041C55F3C1BA8682FF",
    "qio-backend.exe": "D3BBE07CE6B0D23633CD5D43B31119F624B8EA236F5B712EB9014197F6298DF5",
}
EXPECTED_DATASETS = {
    "D0": {"cards": 0, "groups": 0, "links": 0},
    "D1": {"cards": 100, "groups": 0, "links": 0},
    "D2": {"cards": 500, "groups": 0, "links": 0},
    "D3": {"cards": 500, "groups": 100, "links": 200},
}
DESKTOP_ACTIONS = ["dragCard", "dragGroup", "pan", "zoom", "backToConversation", "enterSettings", "backFromSettings"]


class Report:
    def __init__(self):
        self.checks = []
        self.errors = []

    def check(self, name, ok, detail=""):
        self.checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1200]})
        if not ok:
            self.errors.append(f"{name}: {detail}")
        return bool(ok)

    def require(self, name, ok, detail=""):
        return self.check(name, ok, detail)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def pct(sorted_vals, p):
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * p
    f = int(k)
    c = min(f + 1, n - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def stats(vals):
    vals = [float(v) for v in vals if isinstance(v, (int, float))]
    if not vals:
        return None
    s = sorted(vals)
    return {
        "n": len(s),
        "median": round(statistics.median(s), 3),
        "min": round(s[0], 3),
        "max": round(s[-1], 3),
        "p25": round(pct(s, 0.25), 3),
        "p75": round(pct(s, 0.75), 3),
        "p95": round(pct(s, 0.95), 3),
        "mean": round(sum(s) / len(s), 3),
    }


def png_info(path):
    p = Path(path)
    if not p.exists() or p.stat().st_size < 24:
        return None
    with p.open("rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return {"width": w, "height": h, "bytes": p.stat().st_size}


def check_binaries(root, report):
    candidates = {
        "qio-B.exe": root / "Agent-B/raw/desktop/native-B/qio-B.exe",
        "qio-T.exe": root / "Agent-B/raw/desktop/native-T/qio-T.exe",
        "qio-S.exe": root / "Agent-B/raw/desktop/native-S/qio-S.exe",
        "qio-backend.exe": root / "Agent-B/raw/desktop/native-B/qio-backend.exe",
    }
    for name, path in candidates.items():
        if name == "qio-S.exe" and not path.exists():
            report.check("binary:" + name, False, "missing S build")
            continue
        if not path.exists():
            report.check("binary:" + name, False, "missing " + str(path))
            continue
        actual = sha256_file(path).upper()
        expected = EXPECTED_SHA.get(name)
        if expected:
            report.check("binary:" + name, actual == expected, f"sha256={actual} expected={expected}")
        else:
            report.check("binary:" + name, True, f"sha256={actual} bytes={path.stat().st_size}")


def check_b_matrix(root, report):
    perf = root / "Agent-B/raw/performance"
    for dname, expected in EXPECTED_DATASETS.items():
        path = perf / f"matrix-BT-{dname}.json"
        if not path.exists():
            report.check(f"matrix:{dname}:file", False, "missing " + str(path))
            continue
        d = load_json(path)
        report.check(f"matrix:{dname}:ok", d.get("meta", {}).get("ok") is True and not d.get("errors"), f"meta.ok={d.get('meta',{}).get('ok')} errors={d.get('errors')}")
        samples = d.get("samples", [])
        warmups = d.get("warmups", [])
        report.check(f"matrix:{dname}:warmups_separate", all(w.get("warmup") is True for w in warmups) and all(s.get("warmup") is False for s in samples), f"warmups={len(warmups)} samples={len(samples)}")
        report.check(f"matrix:{dname}:no_invalid_in_samples", all(s.get("valid") is True for s in samples), f"invalid_in_samples={sum(1 for s in samples if not s.get('valid'))}")
        report.check(f"matrix:{dname}:invalid_attempts_recorded", isinstance(d.get("invalidAttempts"), list), f"invalidAttempts={len(d.get('invalidAttempts', []))}")
        # dataset counts and digests
        ds = d.get("datasets", {}).get(dname, {})
        report.check(f"matrix:{dname}:expected_counts", ds.get("expected") == expected, f"expected={ds.get('expected')} want={expected}")
        digs = {v: ds.get("digests", {}).get(v, {}).get("semanticSha256") for v in ("B", "T")}
        report.check(f"matrix:{dname}:digest_BT_equal", bool(digs.get("B")) and digs.get("B") == digs.get("T"), f"digests={digs}")
        for v in ("B", "T"):
            vd = ds.get("digests", {}).get(v, {})
            report.check(f"matrix:{dname}:{v}:counts", vd.get("counts") == expected, f"counts={vd.get('counts')} want={expected}")
        # per-version valid samples and medians
        for v in ("B", "T"):
            vs = [s for s in samples if s.get("version") == v and s.get("valid") is True and s.get("warmup") is False]
            report.check(f"matrix:{dname}:{v}:valid_samples", len(vs) >= 10, f"n={len(vs)} need>=10")
            for act in DESKTOP_ACTIONS:
                applicable = True
                if act == "dragCard" and expected["cards"] == 0:
                    applicable = False
                if act == "dragGroup" and expected["groups"] == 0:
                    applicable = False
                if not applicable:
                    continue
                vals = []
                for s in vs:
                    a = (s.get("actions") or {}).get(act) or {}
                    if isinstance(a, dict) and isinstance(a.get("ms"), (int, float)):
                        vals.append(a["ms"])
                st = stats(vals)
                report.check(f"matrix:{dname}:{v}:{act}:n>=10", st is not None and st["n"] >= 10, f"stats={st}")
                if st:
                    report.check(f"matrix:{dname}:{v}:{act}:median_recomputed", True, f"median={st['median']} n={st['n']} min={st['min']} max={st['max']} p95={st['p95']}")
        # warmup count per version
        for v in ("B", "T"):
            wv = [w for w in warmups if w.get("version") == v]
            report.check(f"matrix:{dname}:{v}:warmup_present", len(wv) >= 1, f"warmups={len(wv)}")


def check_visual(root, report):
    shots = root / "Agent-B/raw/screenshots"
    if not shots.exists():
        report.check("visual:screenshots_dir", False, "missing " + str(shots))
        return
    pngs = sorted(shots.rglob("*.png"))
    report.check("visual:screenshots_count", len(pngs) >= 10, f"png_count={len(pngs)}")
    bad = []
    for p in pngs:
        info = png_info(p)
        if not info or info["width"] < 300 or info["height"] < 200 or info["bytes"] < 5000:
            bad.append(str(p))
    report.check("visual:screenshots_valid_png", not bad, f"bad={bad[:5]}")



def check_agent_a(root, report):
    path = root / "Agent-A/raw/lead/endurance-v3.json"
    if not path.exists():
        report.check("agentA:raw_file", False, "missing " + str(path))
        return
    d = load_json(path)
    valid = d.get("validActions", 0)
    ops = d.get("ops", [])
    report.check("agentA:valid_actions_ge_1500", isinstance(valid, int) and valid >= 1500, f"validActions={valid}")
    report.check("agentA:ops_count_matches_valid", len(ops) == valid, f"ops={len(ops)} valid={valid}")
    report.check("agentA:failed_retries_recorded", isinstance(d.get("failedActions"), int) and isinstance(d.get("retries"), int), f"failed={d.get('failedActions')} retries={d.get('retries')}")
    samples = d.get("samples", [])
    labels = [s.get("label") for s in samples]
    expected_labels = [str(i) for i in range(0, 1501, 100)]
    report.check("agentA:samples_every_100", all(l in labels for l in expected_labels), f"labels={labels}")
    ids = {json.dumps(s.get("identity"), sort_keys=True) for s in samples if s.get("identity")}
    report.check("agentA:document_identity_count_eq_1", len(ids) == 1 and all(s.get("identityOk") for s in samples), f"identity_count={len(ids)}")
    nav = d.get("navEvents", [])
    unexpected = [n for n in nav if n.get("identity") and n.get("identity") != d.get("identity")]
    report.check("agentA:unexpected_reload_count_eq_0", len(unexpected) == 0, f"nav_events={len(nav)} unexpected={len(unexpected)}")
    report.check("agentA:unexpected_restart_count_eq_0", not d.get("crashed") and not d.get("disconnected") and not d.get("closed"), f"crashed={d.get('crashed')} disconnected={d.get('disconnected')} closed={d.get('closed')}")
    report.check("agentA:no_page_errors", len(d.get("pageErrors", [])) == 0, f"pageErrors={len(d.get('pageErrors', []))}")
    snaps = d.get("snapshots", [])
    names = {s.get("name") for s in snaps}
    need = {"H0-natural", "H0-gc", "H1-natural", "H1-gc", "H2-natural", "H2-gc", "H3-natural", "H3-gc"}
    report.check("agentA:snapshots_H0_H3", need.issubset(names), f"snapshots={sorted(names)}")
    for s in snaps:
        if s.get("name") in need:
            sp = Path(s.get("path", ""))
            report.check("agentA:snapshot_file:" + s["name"], sp.exists() and sp.stat().st_size > 1_000_000, f"bytes={sp.stat().st_size if sp.exists() else 0}")
    ver = d.get("version", {})
    report.check("agentA:git_sha_actual", ver.get("gitSha") == "22d7bd1d282d06d75533425fd236768ebd37a618", f"gitSha={ver.get('gitSha')}")
    report.check("agentA:dist_manifest", bool(ver.get("dist", {}).get("manifestSha256")), f"dist={ver.get('dist')}")
    script = Path(ver.get("script", {}).get("path", ""))
    report.check("agentA:script_sha256", script.exists() and sha256_file(script) == ver.get("script", {}).get("sha256"), f"script={script}")
    text = script.read_text(encoding="utf-8") if script.exists() else ""
    report.check("agentA:no_hardcoded_old_sha", "fd75a29e" not in text, "script must not hardcode the old S/T version; gitSha is derived from git")
    report.check("agentA:no_reload", "page.reload(" not in text, "formal harness must not reload the main page")
    report.check("agentA:single_goto", text.count("page.goto(") == 1, f"page.goto_count={text.count('page.goto(')}")
    report.check("agentA:no_console_listener", 'page.on("console"' not in text and "page.on('console'" not in text, "console listener can retain DOM via DevTools console")
    report.check("agentA:no_locators_or_handles", ".locator(" not in text and "wait_for_selector" not in text and "wait_for_function" not in text and "query_selector" not in text, "formal harness must use coordinate input and primitive-returning evaluate only")
    by_label = {s.get("label"): s for s in samples}
    if "0" in by_label and "1500" in by_label:
        h0, h3 = by_label["0"], by_label["1500"]
        report.check("agentA:dom_nodes_growth_bounded", h3["domNodes"] <= max(h0["domNodes"] * 1.5, h0["domNodes"] + 5000), f"H0={h0['domNodes']} H3={h3['domNodes']}")
        report.check("agentA:listeners_growth_bounded", h3["jsEventListeners"] <= max(h0["jsEventListeners"] * 1.5, h0["jsEventListeners"] + 1000), f"H0={h0['jsEventListeners']} H3={h3['jsEventListeners']}")
        report.check("agentA:js_heap_growth_bounded", h3["jsHeapUsed"] <= max(h0["jsHeapUsed"] * 1.5, h0["jsHeapUsed"] + 20 * 1048576), f"H0={h0['jsHeapUsed']} H3={h3['jsHeapUsed']}")


def check_s1s5(root, report):
    path = root / "Agent-B/raw/performance/s1s5-BS.json"
    if not path.exists():
        report.check("s1s5:file", False, "missing " + str(path))
        return
    d = load_json(path)
    report.check("s1s5:ok", d.get("meta", {}).get("ok") is True and not d.get("errors"), f"meta.ok={d.get('meta',{}).get('ok')} errors={d.get('errors')}")
    samples = d.get("samples", [])
    warmups = d.get("warmups", [])
    report.check("s1s5:warmups_separate", all(w.get("warmup") is True for w in warmups) and all(s.get("warmup") is False for s in samples), f"warmups={len(warmups)} samples={len(samples)}")
    report.check("s1s5:no_invalid_in_samples", all(s.get("valid") is True for s in samples), f"invalid={sum(1 for s in samples if not s.get('valid'))}")
    expected = {"S1": {"cards": 20, "groups": 3, "links": 6}, "S5": {"cards": 1000, "groups": 200, "links": 200}}
    for sc, exp in expected.items():
        ds = d.get("datasets", {}).get(sc, {})
        report.check(f"s1s5:{sc}:expected_counts", ds.get("expected") == exp, f"expected={ds.get('expected')} want={exp}")
        digs = {v: ds.get("digests", {}).get(v, {}).get("semanticSha256") for v in ("B", "S")}
        report.check(f"s1s5:{sc}:digest_BS_equal", bool(digs.get("B")) and digs.get("B") == digs.get("S"), f"digests={digs}")
    summary = {}
    sp = root / "Agent-B/raw/performance/summary.json"
    if sp.exists():
        summary = load_json(sp).get("s1s5", {})
    rows = summary.get("rows", [])
    for sc, acts in (("S1", ["dragCard"]), ("S5", ["pan", "zoom"])):
        for v in ("B", "S"):
            vs = [s for s in samples if s.get("scenario") == sc and s.get("version") == v and s.get("valid") is True and s.get("warmup") is False]
            report.check(f"s1s5:{sc}:{v}:valid_samples", len(vs) >= 12, f"n={len(vs)} need>=12")
            for act in acts:
                vals = []
                for s in vs:
                    a = (s.get("actions") or {}).get(act) or {}
                    if isinstance(a, dict) and isinstance(a.get("ms"), (int, float)):
                        vals.append(a["ms"])
                st = stats(vals)
                report.check(f"s1s5:{sc}:{v}:{act}:n>=12", st is not None and st["n"] >= 12, f"stats={st}")
                if st:
                    report.check(f"s1s5:{sc}:{v}:{act}:median_recomputed", True, f"median={st['median']} n={st['n']} min={st['min']} max={st['max']} p95={st['p95']}")
                    row = next((r for r in rows if r.get("scenario") == sc and r.get("action") == act), None)
                    if row:
                        reported = ((row.get("versions", {}).get(v) or {}).get("ms") or {}).get("median")
                        report.check(f"s1s5:{sc}:{v}:{act}:summary_median_matches", reported is not None and abs(float(reported) - st["median"]) < 0.01, f"reported={reported} recomputed={st['median']}")



def check_s4(root, report):
    perf = root / "Agent-B/raw/performance"
    files = sorted([p for p in perf.glob("s4-BST-*.json") if "aborted" not in p.name])
    if (perf / "s4-BST.json").exists():
        files.append(perf / "s4-BST.json")
    if not files:
        report.check("s4:files", False, "no s4-BST-*.json")
        return
    samples, warmups, invalid = [], [], []
    for f in files:
        d = load_json(f)
        report.check("s4:" + f.name + ":ok", d.get("meta", {}).get("ok") is True and not d.get("errors"), f"meta.ok={d.get('meta',{}).get('ok')} errors={d.get('errors')}")
        samples.extend(d.get("samples", [])); warmups.extend(d.get("warmups", [])); invalid.extend(d.get("invalidAttempts", []))
        ds = d.get("datasets", {}).get("D3", {})
        if ds:
            report.check("s4:" + f.name + ":expected_counts", ds.get("expected") == {"cards": 500, "groups": 100, "links": 200}, f"expected={ds.get('expected')}")
        digs = {v: ds.get("digests", {}).get(v, {}).get("semanticSha256") for v in ("B", "S", "T")} if ds else {}
        if any(digs.values()):
            report.check("s4:" + f.name + ":digest_BST_equal", bool(digs.get("B")) and digs.get("B") == digs.get("S") == digs.get("T"), f"digests={digs}")
        else:
            sample_digs = {((s.get("reset") or {}).get("digest") or {}).get("semanticSha256") for s in d.get("samples", []) if s.get("valid")}
            report.check("s4:" + f.name + ":sample_digest_expected", sample_digs == {"4f48f28c16e196adeecd2e4c74c7dc944f2a76d52872c4d2851e93c5e56a2fa0"}, f"sample_digests={sample_digs}")
    report.check("s4:warmups_separate", all(w.get("warmup") is True for w in warmups) and all(s.get("warmup") is False for s in samples), f"warmups={len(warmups)} samples={len(samples)}")
    invalid_samples = [s for s in samples if s.get("valid") is not True]
    report.check("s4:invalid_samples_recorded", len(invalid_samples) == 0 or len(invalid) >= len(invalid_samples), f"invalid_samples={len(invalid_samples)} invalidAttempts={len(invalid)}")
    report.check("s4:valid_samples_present", sum(1 for s in samples if s.get("valid") is True) >= 36, f"valid={sum(1 for s in samples if s.get('valid') is True)}")
    summary = {}
    sp = root / "Agent-B/raw/performance/summary.json"
    if sp.exists():
        summary = load_json(sp).get("s4", {})
    rows = summary.get("rows", [])
    for cond in ("fresh", "after_drag_pan", "after_drag_pan_saved"):
        for v in ("B", "S", "T"):
            vs = [s for s in samples if s.get("condition") == cond and s.get("version") == v and s.get("valid") is True and s.get("warmup") is False]
            report.check(f"s4:{cond}:{v}:valid_samples", len(vs) >= 12, f"n={len(vs)} need>=12")
            vals = [((s.get("zoom") or {}).get("ms")) for s in vs if isinstance((s.get("zoom") or {}).get("ms"), (int, float))]
            st = stats(vals)
            report.check(f"s4:{cond}:{v}:zoom_ms:n>=12", st is not None and st["n"] >= 12, f"stats={st}")
            if st:
                report.check(f"s4:{cond}:{v}:zoom_ms:median_recomputed", True, f"median={st['median']} n={st['n']} min={st['min']} max={st['max']} p95={st['p95']}")
                row = next((r for r in rows if r.get("condition") == cond), None)
                if row:
                    reported = ((row.get("versions", {}).get(v) or {}).get("zoomMs") or {}).get("median")
                    report.check(f"s4:{cond}:{v}:summary_median_matches", reported is not None and abs(float(reported) - st["median"]) < 0.01, f"reported={reported} recomputed={st['median']}")
            if cond in ("after_drag_pan", "after_drag_pan_saved"):
                ok_pre = all(((s.get("precondition") or {}).get("dragCard") or {}).get("valid") is True and ((s.get("precondition") or {}).get("pan") or {}).get("valid") is True for s in vs)
                report.check(f"s4:{cond}:{v}:precondition_valid", ok_pre, "dragCard+pan precondition valid")
            if cond == "after_drag_pan_saved":
                ok_save = all(isinstance((s.get("precondition") or {}).get("saveWaitBeforeZoom"), dict) for s in vs)
                report.check(f"s4:{cond}:{v}:save_wait_recorded", ok_save, "saveWaitBeforeZoom recorded")
            fields_ok = all(all(k in (s.get("zoom") or {}) for k in ("firstWheelToRafChangedMs", "maxFrameGapMs", "metricsDelta", "gc", "pendingAtStart", "pendingAtEnd", "savesDuringZoom")) for s in vs)
            report.check(f"s4:{cond}:{v}:metrics_fields", fields_ok, "first response/max gap/metrics/gc/autosave fields present")


def check_resources(root, report):
    path = root / "Agent-B/raw/performance/resources-BTS.json"
    if not path.exists():
        report.check("resources:file", False, "missing " + str(path))
        return
    d = load_json(path)
    report.check("resources:ok", d.get("meta", {}).get("ok") is True and not d.get("errors"), f"meta.ok={d.get('meta',{}).get('ok')} errors={d.get('errors')}")
    samples = d.get("samples", [])
    report.check("resources:sample_count", len(samples) >= 6, f"samples={len(samples)}")
    stages = {"startup_stable", "interactive_mount", "after_drag", "after_zoom", "after_back_conversation", "after_idle"}
    for s in samples:
        key = f"resources:{s.get('dataset')}:{s.get('version')}"
        report.check(key + ":valid", s.get("valid") is True, f"errors={s.get('errors')}")
        got = {st.get("label") for st in s.get("stages", [])}
        report.check(key + ":stages", stages.issubset(got), f"stages={sorted(got)}")
        for st in s.get("stages", []):
            cats = st.get("categories", {})
            report.check(key + ":" + str(st.get("label")) + ":categories", all(k in cats for k in ("qio_main", "webview2", "backend")), f"categories={list(cats.keys())}")
            report.check(key + ":" + str(st.get("label")) + ":gpu", bool((st.get("gpu") or {}).get("ok")), f"gpu={st.get('gpu')}")


def check_visual(root, report):
    path = root / "Agent-B/raw/performance/visual-BT.json"
    if not path.exists():
        report.check("visual:file", False, "missing " + str(path))
        return
    d = load_json(path)
    report.check("visual:ok", d.get("meta", {}).get("ok") is True and not d.get("errors"), f"meta.ok={d.get('meta',{}).get('ok')} errors={d.get('errors')}")
    samples = d.get("samples", [])
    report.check("visual:versions", {s.get("version") for s in samples} >= {"B", "T"}, f"versions={[s.get('version') for s in samples]}")
    for s in samples:
        for dname, ds in (s.get("datasets") or {}).items():
            key = f"visual:{s.get('version')}:{dname}"
            report.check(key + ":valid", ds.get("valid") is True, f"errors={ds.get('errors')}")
            shots = ds.get("shots", [])
            report.check(key + ":shots", len(shots) >= 1, f"shots={len(shots)}")
            for sh in shots:
                px = sh.get("pixel") or {}
                report.check(key + ":" + str(sh.get("name")) + ":not_white", px.get("available") is True and px.get("whiteScreen") is False, f"pixel={px}")
    comps = d.get("comparisons", [])
    report.check("visual:comparisons", len(comps) >= 6, f"comparisons={len(comps)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--acceptance-root", default="D:/qio-dev/QIO_Phase3A_Final_Acceptance")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()
    root = Path(args.acceptance_root)
    report = Report()
    check_binaries(root, report)
    check_b_matrix(root, report)
    check_visual(root, report)
    check_agent_a(root, report)
    check_s1s5(root, report)
    check_s4(root, report)
    check_resources(root, report)
    check_visual(root, report)
    result = {"ok": not report.errors, "checks": report.checks, "errors": report.errors}
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for c in report.checks:
        print(("PASS " if c["ok"] else "FAIL ") + c["name"] + (" :: " + c["detail"] if c["detail"] else ""))
    print(f"SUMMARY: {sum(1 for c in report.checks if c['ok'])}/{len(report.checks)} checks passed")
    return 0 if not report.errors else 1


if __name__ == "__main__":
    sys.exit(main())
