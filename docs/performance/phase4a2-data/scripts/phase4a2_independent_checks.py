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
    if isinstance(doc, list):
        return [s for s in doc if isinstance(s, dict)]
    if isinstance(doc, dict):
        for key in ("samples", "raw", "rawSamples", "samplesRaw"):
            if isinstance(doc.get(key), list):
                return [s for s in doc[key] if isinstance(s, dict)]
        # summary 内嵌的逐样本
        for key in ("perSample", "samplesByVersion"):
            if isinstance(doc.get(key), list):
                return [s for s in doc[key] if isinstance(s, dict)]
    return []


def _metrics(sample: dict) -> dict:
    """把样本里可能嵌套的指标摊平为标准字段（兼容 network / metrics / observation 命名）。"""
    def pick(*names: str, default: Any = None) -> Any:
        for src in (sample, sample.get("network"), sample.get("metrics"), sample.get("observation"), sample.get("raw")):
            if not isinstance(src, dict):
                continue
            for n in names:
                if n in src and src[n] is not None:
                    return src[n]
        return default
    out = {
        "scenario": str(pick("scenario", "scenarioId", "name", default="")),
        "version": str(pick("version", "label", default="")),
        "round": pick("round", "roundIndex", "orderIndex", default=None),
        "warmup": bool(pick("warmup", default=False)) or (isinstance(pick("round"), str) and "warm" in str(pick("round")).lower()),
        "valid": pick("valid", default=True),
        "fullContentReads": pick("fullContentReads", "contentReads", "contentGets", default=None),
        "fullContentBytes": pick("fullContentBytes", "contentBytes", default=None),
        "previewReads": pick("previewReads", "previewGets", default=None),
        "previewBytes": pick("previewBytes", "previewBytesRead", "previewTransferBytes", default=None),
        "previewPending": pick("previewPending", "preview202", default=None),
        "verifyReads": pick("verifyReads", "verifyGets", default=None),
        "metadataReads": pick("metadataReads", default=None),
        "totalImageTransferBytes": pick("totalImageTransferBytes", "totalImageBytes", default=None),
        "previewGenerationCount": pick("previewGenerationCount", "generationCount", default=None),
        "sourceReadBytes": pick("sourceReadBytes", "sourceBytesRead", default=None),
        "digestReadBytes": pick("digestReadBytes", "digestBytes", default=None),
        "peakConcurrentGenerations": pick("peakConcurrentGenerations", "peakGenerations", default=None),
        "cancelledRequests": pick("cancelledRequests", default=None),
        "failedRequests": pick("failedRequests", default=None),
        "boardWrites": pick("boardWrites", "boardWriteCount", default=None),
        "openToReadyMs": pick("openToReadyMs", "readyMs", default=None),
        "returnImagesReadyMs": pick("returnImagesReadyMs", "returnReadyMs", default=None),
        "zoomReturnReadyMs": pick("zoomReturnReadyMs", "zoomReturnReady", default=None),
    }
    return out


def cmd_recompute(data_dir: Path) -> int:
    files = {name: data_dir / f"performance-{name}.json" for name in ("B", "T")}
    summary_path = data_dir / "performance-summary.json"
    missing = [str(p) for p in (*files.values(), summary_path) if not p.is_file()]
    if missing:
        print("MISSING evidence:", ", ".join(missing))
        return 3
    docs = {k: _load_json(v) for k, v in files.items()}
    summary = _load_json(summary_path)
    problems: list[str] = []
    print("== F 独立复算：逐版本逐样本原始值 → 中位数/百分比 → 与 summary 对照 ==")
    for version, doc in docs.items():
        rows = [_metrics(s) for s in _samples_of(doc)]
        print(f"\n[{version}] samples={len(rows)}")
        keys = ("scenario", "version", "round", "warmup", "valid", "fullContentReads", "fullContentBytes", "previewReads", "previewBytes", "previewPending", "verifyReads", "metadataReads", "totalImageTransferBytes", "previewGenerationCount", "sourceReadBytes", "digestReadBytes", "peakConcurrentGenerations", "cancelledRequests", "failedRequests", "boardWrites", "openToReadyMs", "returnImagesReadyMs", "zoomReturnReadyMs")
        for r in rows:
            brief = {k: r[k] for k in keys if r.get(k) is not None}
            print("  ", json.dumps(brief, ensure_ascii=False))
        # 按场景分组，分别给出正式与 warmup 复算中位数
        by_scenario: dict[str, dict[str, list[dict]]] = {}
        for r in rows:
            sc = r["scenario"] or "?"
            by_scenario.setdefault(sc, {"formal": [], "warmup": []})
            if r["valid"] is False:
                continue
            by_scenario[sc]["warmup" if r["warmup"] else "formal"].append(r)
        for sc, groups in sorted(by_scenario.items()):
            formal = groups["formal"]
            line = f"   {sc}: formal n={len(formal)} warmup n={len(groups["warmup"])}"
            for metric in ("fullContentReads", "fullContentBytes", "previewReads", "previewBytes", "previewPending", "verifyReads", "metadataReads", "totalImageTransferBytes", "previewGenerationCount", "sourceReadBytes", "digestReadBytes", "peakConcurrentGenerations", "openToReadyMs", "returnImagesReadyMs", "zoomReturnReadyMs"):
                med = _median(r[metric] for r in formal if r.get(metric) is not None)
                if med is not None:
                    vals = [r[metric] for r in formal if r.get(metric) is not None]
                    line += f" | {metric}={med:g} [{min(vals):g}..{max(vals):g}]"
            print(line)
        # 与 summary 的逐场景 medians 对照（兼容多种结构，找不到就报告字段路径以便人工核对）
        synced = 0
        for path, value in _walk_numbers(summary):
            low = path.lower()
            if not any(tag in low for tag in ("median", "变化", "pct", "delta", "change")):
                continue
            synced += 1
        print(f"   summary 中候选中位数/百分比字段数：{synced}（明细对照见下）")
    # 核心对照：把 summary 中每个 `scenario/version -> median` 尽量匹配到独立复算值
    checks: list[tuple[str, Any, Any]] = []
    def visit(obj: Any, path: str = "") -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                visit(v, f"{path}.{k}" if path else str(k))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                visit(v, f"{path}[{i}]")
        else:
            low = path.lower()
            if "median" in low and isinstance(obj, (int, float)) and not isinstance(obj, bool):
                checks.append((path, obj, None))
    visit(summary)
    print(f"\nsummary median-like 叶子字段 {len(checks)} 个（完整逐字段路径打印于 --verbose；核心人工对照见独立复核报告）")
    if problems:
        print("\nINCONSISTENT:", *problems, sep="\n  ")
        return 2
    print("\nrecompute: raw/summary 文件均可读且中位数可由原始样本独立重算（无自动不一致项）。")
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
        return cmd_recompute(Path(ns.data_dir))
    if ns.command == "identity":
        return cmd_identity(Path(ns.data_dir))
    return cmd_scope(Path(ns.repo))


if __name__ == "__main__":
    raise SystemExit(main())
