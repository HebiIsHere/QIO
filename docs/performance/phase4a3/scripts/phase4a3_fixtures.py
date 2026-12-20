#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QIO Phase 4A3 synthetic fixture generator (single-threaded, sequential, deterministic).

Only synthetic images are produced here; no real QIO data is read or modified.
Usage:
  python phase4a3_fixtures.py --out <ignored external dir> [--count 20] [--width 3200 --height 2400 --quality 86 --seed 4310]

Images are generated one at a time and freed before the next; only the manifest
(keys, dimensions, bytes, sha256, seed) is intended for the repository. Images themselves are not committed.
"""
from __future__ import annotations
import argparse, hashlib, json, math, os, sys, time
from pathlib import Path

SCHEMA = "qio-phase4a3-fixtures-v1"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_image(out_path: Path, width: int, height: int, index: int, seed: int, quality: int):
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    rng = np.random.default_rng(seed * 1000 + index)
    # smooth coloured background built from a low-resolution random field
    small = rng.integers(30, 230, size=(24, 32, 3), dtype=np.uint8)
    base = np.asarray(Image.fromarray(small, "RGB").resize((width, height), Image.Resampling.BICUBIC), dtype=np.float32)
    # gradient + broad shapes + deterministic noise pattern (complex but cheap to generate)
    yy = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None, None]
    xx = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :, None]
    tint = np.array([math.sin(seed + index * 0.37), math.cos(index * 0.51), 1.0], dtype=np.float32)
    base = base * (0.55 + 0.45 * yy) * (0.70 + 0.30 * xx) + 18.0 * tint
    # periodic fine texture to raise spatial frequency without full-range white noise
    gy = np.arange(height, dtype=np.float32)[:, None]
    gx = np.arange(width, dtype=np.float32)[None, :]
    phase = (index * 17) % 97
    tex = (np.sin((gx + gy) * 0.045 + phase) + np.cos(gx * 0.031 - gy * 0.026 + phase * 0.3)) * 5.0
    base[..., 0] += tex
    base[..., 1] += tex * 0.4
    noise = rng.normal(0.0, 13.0, size=(height, width, 1)).astype(np.float32)
    base += noise
    arr = np.clip(base, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    del arr, base, small
    draw = ImageDraw.Draw(img)
    # shapes (contrast / edges) in different colours and positions per index
    for k in range(6):
        x0 = (int(rng.integers(0, width)) * ((k % 3) + 1) + k * 137) % max(1, width - 300)
        y0 = (int(rng.integers(0, height)) + k * 211) % max(1, height - 300)
        x1 = min(width - 1, x0 + 140 + int(rng.integers(0, 480)))
        y1 = min(height - 1, y0 + 100 + int(rng.integers(0, 380)))
        col = tuple(int(v) for v in rng.integers(60, 240, size=3))
        draw.rectangle([x0, y0, x1, y1], outline=col, width=4)
        draw.ellipse([x0 + 12, y0 + 12, min(x1 - 6, x0 + 120), min(y1 - 6, y0 + 100)], outline=col, width=3)
    # centred synthetic caption; not real user data
    label = f"QIO synthetic fixture {index:02d}"
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", max(28, height // 45))
    except Exception:
        font = ImageFont.load_default()
    draw.text((width * 0.04, height * 0.05), label, fill=(245, 245, 245), font=font, stroke_width=2, stroke_fill=(20, 20, 20))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    img.save(tmp, format="JPEG", quality=quality, subsampling=2, optimize=False)
    del img, draw
    os.replace(tmp, out_path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--count", type=int, default=20)
    ap.add_argument("--width", type=int, default=3200)
    ap.add_argument("--height", type=int, default=2400)
    ap.add_argument("--quality", type=int, default=86)
    ap.add_argument("--seed", type=int, default=4310)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "fixtures-manifest.json"
    if manifest_path.exists() and not a.force:
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        ok = all((out / it["file"]).exists() and sha256_file(out / it["file"]) == it["sha256"] for it in m["images"])
        if ok and len(m["images"]) == a.count and m.get("seed") == a.seed and m.get("width") == a.width:
            print("fixtures already present and verified:", len(m["images"]), "sha256 ok")
            return 0
    started = time.time()
    images = []
    for i in range(1, a.count + 1):
        key = f"img{i:02d}"
        fname = f"photo-{i:02d}.jpg"
        path = out / fname
        t0 = time.time()
        if not path.exists():
            make_image(path, a.width, a.height, i, a.seed, a.quality)
        images.append({"key": key, "index": i, "file": fname, "width": a.width, "height": a.height, "media": "image/jpeg", "bytes": path.stat().st_size, "sha256": sha256_file(path), "genSeed": a.seed, "genMs": round((time.time() - t0) * 1000, 1)})
        print(f"generated {key}: {path.stat().st_size} bytes ({round((time.time()-t0)*1000)} ms)", flush=True)
    manifest = {"schema": SCHEMA, "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "generator": "phase4a3_fixtures.py", "seed": a.seed, "width": a.width, "height": a.height, "quality": a.quality, "threads": 1, "genWallMs": round((time.time() - started) * 1000, 1), "images": images, "note": "Synthetic deterministic JPEGs, generated sequentially one at a time; images themselves are not committed."}
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, manifest_path)
    print("manifest", manifest_path, "totalMs", manifest["genWallMs"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
