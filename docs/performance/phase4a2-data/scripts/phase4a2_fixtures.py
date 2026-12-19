# -*- coding: utf-8 -*-
"""Phase 4A2 synthetic fixture generator (Pillow + numpy; no network, no production data).

Generates deterministic local-only test images into a caller-provided --out directory:
  8 distinct 3200x2400 JPEG photos (same seed/algorithm as Phase 4A1 probe fixtures -> B/T comparable),
  portrait.jpg (2000x3000), long.jpg (1200x6000, image so the preview API may generate tiers),
  transparent.png (1800x1200 RGBA), exif-rotate.jpg (stored 1800x1200, EXIF Orientation=6 => display 1200x1800),
  text-sheet.png (1600x1200 opaque text/fine lines), lines-thin.png (1600x1200 transparent thin lines),
  small-400.png (400x300; longest side <= 512 => preview unavailable/fallback original).
Only this script and its compact manifest summary are committed; generated high-resolution fixtures are NOT.
"""
from __future__ import annotations
import argparse, hashlib, json, random, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

W, H = 3200, 2400

def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def _entry(out: Path, key: str, p: Path, *, stored_w: int, stored_h: int, display_w: int, display_h: int, media: str, kind: str, alpha: bool = False, exif_orientation: int | None = None, note: str = ""):
    return {"key": key, "file": p.name, "storedWidth": stored_w, "storedHeight": stored_h, "displayWidth": display_w, "displayHeight": display_h,
            "media": media, "fixtureKind": kind, "hasAlpha": alpha, "exifOrientation": exif_orientation, "bytes": p.stat().st_size, "sha256": _sha(p), "note": note}

def _font(name: str, size: int):
    for cand in (Path("C:/Windows/Fonts") / name, Path("C:/Windows/Fonts/segoeui.ttf"), Path("C:/Windows/Fonts/arial.ttf")):
        try:
            if cand.exists(): return ImageFont.truetype(str(cand), size)
        except Exception:
            pass
    return ImageFont.load_default()

def generate(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    items = []
    import numpy as np
    for i in range(8):
        rnd = random.Random(4100 + i)
        bg = (30 + i * 22 % 200, 70 + i * 31 % 170, 120 + i * 17 % 120)
        im = Image.new("RGB", (W, H), bg)
        d = ImageDraw.Draw(im)
        for k in range(0, W, 8):
            c = ((bg[0] + k // 16) % 256, (bg[1] + k // 20 + i * 9) % 256, (bg[2] + k // 24 + i * 7) % 256)
            d.line([(k, 0), (k - 600, H)], fill=c, width=10)
        for j in range(36):
            x0 = rnd.randrange(0, W - 200); y0 = rnd.randrange(0, H - 200)
            x1 = x0 + rnd.randrange(120, 900); y1 = y0 + rnd.randrange(120, 700)
            col = (rnd.randrange(40, 250), rnd.randrange(40, 250), rnd.randrange(40, 250))
            if j % 3 == 0: d.ellipse([x0, y0, x1, y1], fill=col)
            elif j % 3 == 1: d.rectangle([x0, y0, x1, y1], fill=col)
            else: d.polygon([(x0, (y0 + y1) // 2), (x1, y0), ((x0 + x1) // 2, y1)], fill=col)
        # A distinctive index band at top-left so preview vs original colour evidence is unambiguous.
        tag = [(240, 40 + i * 24, 40), (30, 120 + i * 15, 220), (250, 210, 30), (40, 180, 90), (170, 60, 210), (20, 190, 200), (240, 120, 20), (230, 230, 230)][i]
        d.rounded_rectangle([60, 60, 520, 230], radius=28, fill=tag)
        d.rectangle([60, 230, 1200, 262], fill=(20, 20, 20))
        for jj, ch in enumerate(str(i + 1)):
            d.text((150 + jj * 120, 80), ch, fill=(250, 248, 240), font=_font("segoeui.ttf", 150))
        arr = np.asarray(im).astype("int16")
        nrng = np.random.default_rng(9000 + i)
        noise = nrng.integers(-24, 25, size=arr.shape, dtype="int16")
        arr = np.clip(arr + noise, 0, 255).astype("uint8")
        im = Image.fromarray(arr, "RGB")
        name = "photo-%02d.jpg" % (i + 1)
        p = out / name
        im.save(p, "JPEG", quality=86, subsampling=2)
        items.append(_entry(out, "img%02d" % (i + 1), p, stored_w=W, stored_h=H, display_w=W, display_h=H, media="image/jpeg", kind="photo", note="distinct 3200x2400 JPEG; seed 4100+%d, noise 9000+%d" % (i, i)))
    # portrait 2000x3000 JPEG
    im = Image.new("RGB", (2000, 3000), (70, 140, 90)); d = ImageDraw.Draw(im)
    for k in range(0, 3000, 12): d.line([(0, k), (2000, k)], fill=((60 + k // 20) % 256, 140, (90 + k // 30) % 256), width=6)
    for j in range(24):
        rnd = random.Random(500 + j); d.ellipse([rnd.randrange(0, 1500), rnd.randrange(0, 2500), rnd.randrange(1500, 2000), rnd.randrange(2500, 3000)], fill=(rnd.randrange(100, 250), rnd.randrange(50, 180), rnd.randrange(80, 230)))
    p = out / "portrait.jpg"; im.save(p, "JPEG", quality=86, subsampling=2)
    items.append(_entry(out, "portrait", p, stored_w=2000, stored_h=3000, display_w=2000, display_h=3000, media="image/jpeg", kind="portrait", note="portrait 2000x3000 JPEG"))
    # long 1200x6000 JPEG (image, so tier previews can be generated: 512 -> 102x512)
    im = Image.new("RGB", (1200, 6000), (245, 243, 235)); d = ImageDraw.Draw(im)
    for k in range(0, 6000, 180):
        d.rounded_rectangle([80, k + 40, 1120, k + 150], radius=18, fill=(225 + (k // 180) % 20, 230, 245)); d.line([(120, k + 95), (760, k + 95)], fill=(60, 70, 90), width=10); d.line([(120, k + 125), (1000, k + 125)], fill=(120, 130, 150), width=6)
    p = out / "long.jpg"; im.save(p, "JPEG", quality=86, subsampling=0)
    items.append(_entry(out, "long", p, stored_w=1200, stored_h=6000, display_w=1200, display_h=6000, media="image/jpeg", kind="long", note="long screenshot-like 1200x6000 JPEG; tier 512 preview expected 102x512"))
    # transparent PNG 1800x1200 RGBA (transparent background, alpha shapes)
    im = Image.new("RGBA", (1800, 1200), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.ellipse([200, 150, 1000, 950], fill=(220, 60, 70, 235)); d.rectangle([880, 380, 1600, 1040], fill=(50, 120, 220, 210)); d.polygon([(500, 800), (900, 300), (1300, 900)], fill=(250, 200, 40, 200))
    p = out / "transparent.png"; im.save(p, "PNG", optimize=False)
    items.append(_entry(out, "transparent", p, stored_w=1800, stored_h=1200, display_w=1800, display_h=1200, media="image/png", kind="transparent", alpha=True, note="1800x1200 RGBA, corners fully transparent; preview must keep alpha (PNG)"))
    # EXIF orientation=6: stored pixels 1800x1200 landscape with arrow left->right; viewer rotates 90deg CW to display 1200x1800 portrait.
    im = Image.new("RGB", (1800, 1200), (248, 246, 240)); d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 900, 600], fill=(200, 60, 60)); d.rectangle([900, 0, 1800, 600], fill=(60, 140, 200)); d.rectangle([0, 600, 900, 1200], fill=(240, 200, 60)); d.rectangle([900, 600, 1800, 1200], fill=(70, 170, 100))
    d.rectangle([150, 470, 1600, 590], fill=(20, 20, 20)); d.polygon([(1650, 530), (1480, 440), (1480, 620)], fill=(250, 250, 250))
    d.text((190, 150), "TOP-LEFT stored", fill=(255, 250, 240), font=_font("segoeui.ttf", 110))
    d.text((980, 150), "TOP-RIGHT stored", fill=(255, 250, 240), font=_font("segoeui.ttf", 110))
    exif = Image.Exif(); exif[274] = 6
    p = out / "exif-rotate.jpg"; im.save(p, "JPEG", quality=88, subsampling=0, exif=exif)
    items.append(_entry(out, "exif", p, stored_w=1800, stored_h=1200, display_w=1200, display_h=1800, media="image/jpeg", kind="exif", exif_orientation=6, note="stored 1800x1200 with EXIF Orientation=6; display dimensions 1200x1800; red/blue/yellow/green quadrants + black arrow make rotation checkable"))
    # text sheet 1600x1200 opaque PNG: small serif/sans/mono text + hairline rules (text/line-art preview quality)
    im = Image.new("RGB", (1600, 1200), (252, 250, 244)); d = ImageDraw.Draw(im)
    f_title = _font("segoeui.ttf", 64); f_body = _font("segoeui.ttf", 28); f_small = _font("segoeui.ttf", 20); f_mono = _font("consola.ttf", 22)
    d.text((70, 55), "Pigment & Paper Notes — Phase 4A2 legibility sheet", fill=(25, 28, 34), font=f_title)
    d.line([(70, 150), (1530, 150)], fill=(25, 28, 34), width=2)
    d.line([(70, 155), (1530, 155)], fill=(200, 60, 60), width=1)
    body = [
        "The quick brown fox jumps over the lazy dog. 0123456789 — hairline legibility under preview tiers.",
        "小字号中文：按需多清晰度预览应保持文字清晰、细线连贯、不出现明显振铃或糊块。",
        "Row of very fine strokes: llllll IIIII ||||| 1px rules below. Aa Bb Cc Dd Ee Ff Gg Hh Ii Jj Kk Ll Mm Nn Oo Pp Qq Rr Ss Tt Uu Vv Ww Xx Yy Zz",
    ]
    for j in range(9):
        d.text((70, 190 + j * 46), body[j % 3] + ("  #%02d" % (j + 1)), fill=(30, 32, 38), font=f_body)
    for j in range(10):
        d.text((70, 640 + j * 34), "mono  %02d  const tier = [64, 128, 256, 512, 1024, 2048];  // preview width <= tier" % (j + 1), fill=(40, 42, 48), font=f_mono)
    for j in range(18):
        y = 1000 + j * 7
        d.line([(70, y), (1530, y)], fill=(30 + j * 5, 30 + j * 3, 40), width=1)
    d.rectangle([70, 1040, 1530, 1160], outline=(30, 30, 40), width=1)
    d.text((86, 1070), "1px frame; tiny 20px footer text: 清晰度按需选择，完整详情仍读原图。", fill=(30, 30, 40), font=f_small)
    p = out / "text-sheet.png"; im.save(p, "PNG", optimize=False)
    items.append(_entry(out, "text", p, stored_w=1600, stored_h=1200, display_w=1600, display_h=1200, media="image/png", kind="text", note="opaque 1600x1200 PNG with 20-64px text and 1-2px rules"))
    # transparent thin lines PNG 1600x1200 RGBA
    im = Image.new("RGBA", (1600, 1200), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    cols = [(220, 50, 50, 255), (40, 110, 220, 255), (20, 150, 90, 255), (230, 160, 20, 255), (120, 60, 200, 255)]
    for j in range(60):
        col = cols[j % len(cols)]
        if j % 3 == 0: d.line([(60, 60 + j * 18), (1540, 60 + j * 18)], fill=col, width=1)
        elif j % 3 == 1: d.line([(60 + j * 24, 60), (60 + j * 24, 1140)], fill=col, width=1)
        else: d.line([(60, 60 + (j * 13) % 1080), (1540, 1140 - (j * 17) % 1080)], fill=col, width=2)
    d.ellipse([620, 380, 980, 820], outline=(20, 20, 24, 255), width=2)
    p = out / "lines-thin.png"; im.save(p, "PNG", optimize=False)
    items.append(_entry(out, "lines", p, stored_w=1600, stored_h=1200, display_w=1600, display_h=1200, media="image/png", kind="lines", alpha=True, note="1600x1200 RGBA thin 1-2px colored lines; preview must keep alpha and line continuity"))
    # small image: longest side 400 <= 512 tier and <=1024 etc -> unavailable preview -> original fallback
    im = Image.new("RGB", (400, 300), (30, 90, 170)); d = ImageDraw.Draw(im)
    d.ellipse([40, 40, 200, 200], fill=(250, 200, 40)); d.rectangle([210, 120, 360, 260], fill=(230, 70, 60))
    p = out / "small-400.png"; im.save(p, "PNG", optimize=False)
    items.append(_entry(out, "small", p, stored_w=400, stored_h=300, display_w=400, display_h=300, media="image/png", kind="small", note="400x300 PNG: longest side <= any tier => preview API 202 unavailable, frontend falls back to original"))
    manifest = {"generator": "phase4a2_fixtures.py (Pillow %s, numpy %s)" % (Image.__version__, np.__version__), "photoWidth": W, "photoHeight": H, "items": items}
    (out / "fixtures-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    m = generate(Path(a.out).resolve())
    print(json.dumps({"generated": len(m["items"]), "totalBytes": sum(x["bytes"] for x in m["items"]), "out": str(Path(a.out).resolve())}, ensure_ascii=False))

if __name__ == "__main__":
    main()
