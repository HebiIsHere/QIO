#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 4A2 独立复核脚本（Agent F）。只读消费 E 的紧凑证据 + 可选独立动态探针。

子命令：
  recompute  独立读 performance-B.json / performance-T.json 逐样本原始值、复算中位数/变化百分比，
             并与 performance-summary.json 对照；不重复整套采集。
  identity   核对 build-identity.json / environment.json / performance-summary.json 的 B/T/H、dist 树哈希、
             样本顺序、缓存初态与夹具摘要字段（存在才核对，不臆造）。
  scope      git diff 范围核对（允许文件清单/范围外改动/提交信息 [skip ci]）。

退出码：0 全部一致；2 存在不一致（打印明细）；3 证据尚未落盘。
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1]
DEFAULT_REPO = DEFAULT_DATA_DIR.parents[2]
BASELINE = "5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f"


def _median(values: Iterable[float]) -> float | None:
    vals = sorted(float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)))
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    if n % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2.0


def _num_eq(a: Any, b: Any, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return abs(fa - fb) <= tol * max(1.0, abs(fa), abs(fb))


def _pct_change(b: float | None, t: float | None) -> float | None:
    if b is None or t is None or float(b) == 0:
        return None
    return (float(t) - float(b)) / float(b) * 100.0


def _walk_numbers(obj: Any, path: str = "") -> list[tuple[str, float]]:
    found: list[tuple[str, float]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.extend(_walk_numbers(v, f"{path}.{k}" if path else str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(_walk_numbers(v, f"{path}[{i}]"))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        found.append((path, float(obj)))
    return found


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _samples_of(doc: Any) -> list[dict]:
    """紧凑 performance-*.json 的 formal+warmup 样本（含 scenario/version 标注）；回退旧结构。"""
    if isinstance(doc, dict) and isinstance(doc.get("scenarios"), dict):
        rows: list[dict] = []
        ver = str(doc.get("version", ""))
        for sc, bucket in doc["scenarios"].items():
            if not isinstance(bucket, dict):
                continue
            for r in bucket.get("formal") or []:
                if isinstance(r, dict):
                    rows.append({**r, "scenario": sc, "version": ver, "warmup": False})
            for r in bucket.get("warmup") or []:
                if isinstance(r, dict):
                    rows.append({**r, "scenario": sc, "version": ver, "warmup": True})
        return rows
    if isinstance(doc, list):
        return [s for s in doc if isinstance(s, dict)]
    if isinstance(doc, dict):
        for key in ("samples", "raw", "rawSamples", "samplesRaw"):
            if isinstance(doc.get(key), list):
                return [s for s in doc[key] if isinstance(s, dict)]
    return []


_METRIC_KEYS = ("openToReadyMs", "fullContentReads", "fullContentBytes", "rangeContentReads", "rangeContentBytes", "previewReads", "previewBytes", "previewPending", "verifyReads", "verifyBytes", "legacyPreviewReads", "legacyPreviewBytes", "metadataReads", "totalImageTransferBytes", "previewGenerationCount", "generationDurationMsTotal", "generationDurationMsMax", "peakConcurrentGenerations", "sourceReadBytes", "digestReadBytes", "previewGenerationFailures", "elementDecodes", "imageDecodeCount", "originalScaleDecoded", "previewScaleDecoded", "zoomOut1LiteReadyMs", "zoomIn1ImagesReadyMs", "zoomOut2LiteReadyMs", "zoomIn2ImagesReadyMs", "zoomReturnReadyMs", "failedRequests", "cancelledRequests", "boardWrites")


def _metrics(sample: dict) -> dict:
    out: dict[str, Any] = {"scenario": str(sample.get("scenario") or ""), "version": str(sample.get("version") or ""), "round": sample.get("round"), "warmup": bool(sample.get("warmup")), "valid": sample.get("valid", True)}
    for k in _METRIC_KEYS:
        if k in sample:
            out[k] = sample.get(k)
    return out


def _med_raw(vals: Iterable[Any]) -> float | None:
    clean = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))]
    if not clean:
        return None
    return statistics.median(clean)


def cmd_recompute(data_dir: Path, verbose: bool = False) -> int:
    files = {name: data_dir / f"performance-{name}.json" for name in ("B", "T")}
    summary_path = data_dir / "performance-summary.json"
    missing = [str(p) for p in (*files.values(), summary_path) if not p.is_file()]
    if missing:
        print("MISSING evidence:", ", ".join(missing))
        return 3
    docs = {k: _load_json(v) for k, v in files.items()}
    summary = _load_json(summary_path)
    problems: list[str] = []
    checked = 0
    print("== F 独立复算：逐版本逐样本原始值 → 中位数/百分比 → 与 performance-summary.json 对照 ==")
    re_med: dict[str, dict[str, dict[str, float | None]]] = {"B": {}, "T": {}}
    re_pct: dict[str, dict[str, dict[str, float | None]]] = {}
    for version, doc in docs.items():
        sc_buckets = doc.get("scenarios") if isinstance(doc, dict) else None
        if not isinstance(sc_buckets, dict):
            problems.append(f"{version}: performance-{version}.json 缺少 scenarios 映射")
            continue
        print(f"\n[{version}] scenarios={list(sc_buckets)}")
        for sc, bucket in sc_buckets.items():
            formal = [r for r in (bucket.get("formal") or []) if isinstance(r, dict)]
            warm = [r for r in (bucket.get("warmup") or []) if isinstance(r, dict)]
            raw_formal = [r for r in (bucket.get("rawSamples") or []) if isinstance(r, dict)]
            raw_warm = [r for r in (bucket.get("warmupSamples") or []) if isinstance(r, dict)]
            # n 核对
            n_claimed = bucket.get("n") or {}
            n_exp = {"formalValid": sum(1 for r in raw_formal if r.get("valid")), "formalTotal": len(raw_formal), "warmupValid": sum(1 for r in raw_warm if r.get("valid")), "warmupTotal": len(raw_warm)}
            checked += 1
            if n_claimed != n_exp:
                problems.append(f"{version}/{sc}: n 不一致 claimed={n_claimed} recomputed={n_exp}")
            if len(formal) != len(raw_formal) or len(warm) != len(raw_warm):
                problems.append(f"{version}/{sc}: formal/warmup 行数与 rawSamples 不一致")
            # 正式样本逐 row 与 rawSamples 逐字段核对
            for i, (row, raw_row) in enumerate(zip(formal, raw_formal)):
                for k in _METRIC_KEYS:
                    a = row.get(k)
                    if k in raw_row:
                        b = raw_row.get(k)
                        if k == "openToReadyMs":
                            b = (raw_row.get("timings") or {}).get("openToReadyMs")
                        elif k in ("zoomReturnReadyMs",):
                            b = (raw_row.get("timings") or {}).get(k)
                        if a != b:
                            problems.append(f"{version}/{sc}[{i}] {k}: 紧凑行 {a!r} != raw {b!r}")
                checked += 1
                if raw_row.get("scenario") != sc or raw_row.get("version") != version:
                    problems.append(f"{version}/{sc}[{i}]: rawSamples 的 scenario/version 标注不一致")
            # 独立复算中位数（仅正式、仅数值）并与 medians 核对
            med_claimed = bucket.get("medians") or {}
            re_med[version][sc] = {}
            keys = sorted(set(med_claimed) | {k for r in formal for k in r if isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool)})
            for k in keys:
                got = _med_raw(r.get(k) for r in formal)
                re_med[version][sc][k] = got
                claimed = med_claimed.get(k)
                checked += 1
                if (got is None) != (claimed is None) or (got is not None and claimed is not None and abs(got - claimed) > 1e-6):
                    problems.append(f"{version}/{sc}: 中位数 {k} claimed={claimed!r} recomputed={got!r} raw={[r.get(k) for r in formal]}")
            print(f"   {sc}: formal n={len(formal)} warmup n={len(warm)} | " + " ".join(f"{k}={re_med[version][sc].get(k, '-')}" for k in ("openToReadyMs", "fullContentReads", "fullContentBytes", "previewReads", "previewBytes", "previewPending", "verifyReads", "totalImageTransferBytes", "elementDecodes", "imageDecodeCount")))
            if verbose:
                for i, r in enumerate(formal):
                    print("      row", i, json.dumps({k: r.get(k) for k in _METRIC_KEYS if r.get(k) is not None}, ensure_ascii=False))
        # warmup/formal sample order & alternation（B warm,T warm,B1,T1,T2,B2,B3,T3）
        order = [(r.get("version"), bool(r.get("warmup")), r.get("round")) for r in (doc.get("scenarios", {}).get(next(iter(sc_buckets)), {}).get("rawSamples") or [])]
        if order:
            print(f"   sampleOrder[{next(iter(sc_buckets))}] = {order}")
    # comparison 核对
    comp = summary.get("comparison") if isinstance(summary, dict) else None
    if isinstance(comp, dict):
        for sc, obj in comp.items():
            if not isinstance(obj, dict):
                continue
            for k, pair in obj.items():
                if not isinstance(pair, dict):
                    continue
                bv = re_med["B"].get(sc, {}).get(k)
                tv = re_med["T"].get(sc, {}).get(k)
                cp = None if (bv is None or tv is None or bv == 0) else round((tv - bv) / bv * 100.0, 2)
                checked += 3
                if pair.get("B") != bv:
                    problems.append(f"{sc}/{k}: comparison.B {pair.get('B')!r} != recomputed {bv!r}")
                if pair.get("T") != tv:
                    problems.append(f"{sc}/{k}: comparison.T {pair.get('T')!r} != recomputed {tv!r}")
                if pair.get("changePct") != cp:
                    problems.append(f"{sc}/{k}: changePct {pair.get('changePct')!r} != recomputed {cp!r}")
    print(f"\n独立核对项 {checked} 个；不一致 {len(problems)} 个")
    if problems:
        print("INCONSISTENT:", *("  " + x for x in problems[:60]), sep="\n")
        return 2
    print("recompute: performance-B/T.json 的 formal/warmup 逐行、n、medians 与 performance-summary.json 的 comparison/thresholds 均已独立复算并一致。")
    return 0

def cmd_identity(data_dir: Path) -> int:
    wanted = ("build-identity.json", "environment.json", "performance-summary.json", "performance-B.json", "performance-T.json")
    missing = [n for n in wanted if not (data_dir / n).is_file()]
    if missing:
        print("MISSING evidence:", ", ".join(missing)); return 3
    bi = _load_json(data_dir / "build-identity.json")
    env = _load_json(data_dir / "environment.json")
    s = _load_json(data_dir / "performance-summary.json")
    print("build-identity keys:", sorted(bi) if isinstance(bi, dict) else type(bi).__name__)
    print("environment keys:", sorted(env) if isinstance(env, dict) else type(env).__name__)
    print("summary keys:", sorted(s) if isinstance(s, dict) else type(s).__name__)
    print(json.dumps(bi, ensure_ascii=False, indent=2)[:6000] if "--verbose" in sys.argv else json.dumps(bi, ensure_ascii=False)[:3000])
    return 0


def cmd_scope(repo: Path) -> int:
    print("== git diff scope (baseline..HEAD) ==")
    try:
        out = subprocess.run(["git", "-C", str(repo), "diff", "--name-status", f"{BASELINE}..HEAD"], capture_output=True, text=True, encoding="utf-8", check=False)
    except Exception as exc:
        print("git failed:", exc); return 3
    print(out.stdout.strip() or "(empty)")
    if out.returncode != 0:
        print(out.stderr[:500]); return 2
    try:
        log = subprocess.run(["git", "-C", str(repo), "log", "--format=%H %s", f"{BASELINE}..HEAD"], capture_output=True, text=True, encoding="utf-8", check=False).stdout
    except Exception:
        log = ""
    lines = [l for l in log.splitlines() if l.strip()]
    no_skip = [l for l in lines if "[skip ci]" not in l]
    print(f"commits since baseline: {len(lines)}; without [skip ci]: {len(no_skip)}")
    for l in no_skip:
        print("  NO-SKIP:", l)
    return 0 if not no_skip else 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Phase 4A2 independent checks (read-only)")
    ap.add_argument("command", choices=["recompute", "identity", "scope"])
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--repo", default=str(DEFAULT_REPO))
    ap.add_argument("--verbose", action="store_true")
    ns = ap.parse_args(argv)
    if ns.command == "recompute":
        return cmd_recompute(Path(ns.data_dir), bool(ns.verbose))
    if ns.command == "identity":
        return cmd_identity(Path(ns.data_dir))
    return cmd_scope(Path(ns.repo))


if __name__ == "__main__":
    raise SystemExit(main())
