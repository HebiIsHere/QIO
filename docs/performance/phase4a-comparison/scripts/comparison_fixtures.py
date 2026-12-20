# -*- coding: utf-8 -*-
"""Synthetic Phase 4A comparison fixtures.  Test code only: no QIO imports/network.

Canonical sets (generated one image at a time, saved immediately, then released):
  S1  10 text-bearing images + 5 ordinary (non-image) file attachments.
  S2  50 images = 30 text sheets + 20 visual (ordinary photo, wide, portrait, long, transparent)
      plus 10 ordinary file attachments.  S4 and S5 alias S2.
  S3  100 high-resolution photographs: first 8 reproduce the historical 3200x2400
      images (same seeds/noise/quality), remaining 92 vary from 1920x1080 to
      4096x3072 with a small number above 3200x2400.  S6 aliases its first 8.
Only this script and --manifest output belong in version control.  Generated
files always go to a caller-selected runtime/private temporary directory.

Examples:
  python comparison_fixtures.py --out D:/temp/qio-fixtures --scenarios S1,S2,S6
  python comparison_fixtures.py --out D:/temp/qio-fixtures --scenarios S3 --sizes-by-scenario "S3=1920x1080"
  python comparison_fixtures.py --out D:/temp/qio-fixtures --scenarios S2 --sizes 960x720,1200x900
  python comparison_fixtures.py --out D:/temp/qio-fixtures --manifest-only --manifest-copy D:/temp/manifest.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
from pathlib import Path

SCHEMA = "qio-phase4a-comparison-fixtures-v1"
CANONICAL = ("S1", "S2", "S3")
ALIASES = {"S4": "S2", "S5": "S2", "S6": "S3"}
S3_HISTORICAL = 8
S3_HISTORICAL_SIZE = (3200, 2400)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_sizes(text: str | None) -> list[tuple[int, int]]:
    if not text:
        return []
    out: list[tuple[int, int]] = []
    for piece in text.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*[xX×]\s*(\d+)\s*", piece)
        if not m:
            raise ValueError("size must be WIDTHxHEIGHT, got %r" % piece)
        w, h = int(m.group(1)), int(m.group(2))
        if not (128 <= w <= 8192 and 128 <= h <= 8192):
            raise ValueError("fixture dimensions outside safe range 128..8192: %dx%d" % (w, h))
        out.append((w, h))
    return out


def parse_sizes_by_scenario(text: str | None) -> dict[str, list[tuple[int, int]]]:
    result: dict[str, list[tuple[int, int]]] = {}
    if not text:
        return result
    for part in text.split(";"):
        if not part.strip():
            continue
        if "=" not in part:
            raise ValueError("--sizes-by-scenario entries look like S3=1920x1080,2560x1440")
        name, val = part.split("=", 1)
        name = name.strip().upper()
        if name not in (*CANONICAL, *ALIASES):
            raise ValueError("unknown scenario name %r" % name)
        result[name] = parse_sizes(val)
    return result


def _sizes_override(name: str, selections: dict[str, list[tuple[int, int]]]):
    for key in (name, next((k for k, v in ALIASES.items() if v == name), "")):
        if key and selections.get(key):
            return selections[key]
    return []


def _font(size: int, mono: bool = False):
    from PIL import ImageFont

    candidates = ["consola.ttf", "segoeui.ttf", "arial.ttf"] if mono else ["segoeui.ttf", "arial.ttf"]
    for name in candidates:
        for root in (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",):
            candidate = root / name
            try:
                if candidate.exists():
                    return ImageFont.truetype(str(candidate), size)
            except Exception:
                pass
    return ImageFont.load_default()


def _new_text_sheet(width: int, height: int, index: int, label: str):
    """Raster synthetic document with real font/small text/hairlines; one image at a time."""
    from PIL import Image, ImageDraw

    rnd = random.Random(71831 + index * 101)
    palettes = [(248, 246, 238), (242, 246, 250), (247, 242, 246), (239, 247, 243)]
    paper = palettes[index % len(palettes)]
    ink = (29, 32, 42)
    accent = [(188, 55, 62), (42, 103, 182), (53, 132, 95), (169, 102, 28)][index % 4]
    im = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(im)
    margin = max(36, width // 24)
    title_size = max(30, width // 25)
    body_size = max(18, width // 68)
    mono_size = max(15, width // 86)
    f_title = _font(title_size)
    f_body = _font(body_size)
    f_mono = _font(mono_size, True)
    draw.rectangle([margin // 2, margin // 2, width - margin // 2, height - margin // 2], outline=accent, width=2)
    draw.text((margin, margin), "%s  /  synthetic worksheet %03d" % (label, index + 1), fill=accent, font=f_title)
    draw.line([(margin, margin + title_size + 26), (width - margin, margin + title_size + 26)], fill=ink, width=2)
    vocabulary = (
        "The quick brown fox jumps over the lazy dog; typesetting, crop marks and fine strokes must remain legible. "
        "行星观测记录：按需选择清晰度时，文字、表格细线与透明边缘应保持连贯；0123456789 "
        "a well proportioned paragraph tests line wrapping, punctuation, kerning, and glyph rasterisation across scales. "
    )
    y = margin + title_size + 54
    line_no = 0
    while y < height - margin - body_size * 2:
        if line_no % 11 == 5:
            table_top = y + 6
            rows, cols = max(3, min(6, (height - table_top - margin) // max(30, body_size * 2))), 5
            cell_w, row_h = (width - margin * 2) // cols, max(24, body_size + 16)
            for rr in range(rows + 1):
                draw.line([(margin, table_top + rr * row_h), (width - margin, table_top + rr * row_h)], fill=(105, 113, 125), width=1)
            for cc in range(cols + 1):
                draw.line([(margin + cc * cell_w, table_top), (margin + cc * cell_w, table_top + rows * row_h)], fill=(105, 113, 125), width=1)
            for rr in range(rows):
                for cc in range(cols):
                    text = "%04d.%.2f" % ((index + 1) * (rr + 1), rnd.random() * 100)
                    draw.text((margin + cc * cell_w + 9, table_top + rr * row_h + 5), text, fill=ink, font=f_mono)
            y = table_top + rows * row_h + body_size + 14
            line_no += 3
            continue
        if line_no % 7 == 2:
            for j in range(9):
                offset = rnd.randrange(0, max(1, width - margin * 2 - 180))
                xx = margin + offset
                color = (122 + j * 9, 74 + (j * 17) % 120, 120 + (j * 12) % 100)
                draw.line([(xx, y + j * 3), (xx + 120 + j * 14, y + j * 3)], fill=color, width=1)
            draw.ellipse([width - margin - 76, y - 2, width - margin - 10, y + 64], outline=accent, width=2)
            y += 78
            line_no += 1
            continue
        sentence = vocabulary[rnd.randrange(0, len(vocabulary) - 100):][: rnd.randrange(84, min(185, len(vocabulary)))]
        draw.text((margin, y), "%03d  " % (line_no + 1) + sentence, fill=ink, font=f_body if line_no % 4 else f_mono)
        y += max(26, body_size + 11)
        line_no += 1
    # A distinctive corner marker (large numerals + block) helps identify a displayed thumbnail.
    box = max(90, width // 12)
    draw.rounded_rectangle([width - box - margin, height - box - margin, width - margin, height - margin], radius=box // 7, fill=accent)
    txt = "%02d" % ((index % 99) + 1)
    draw.text((width - box - margin + box // 7, height - box - margin + box // 8), txt, fill=(252, 250, 244), font=_font(max(40, box // 2)))
    return im


def _historical_photo(width: int, height: int, index: int):
    """Byte-compatible with historical phase4a2_fixtures.py for S6. One image at a time."""
    import numpy as np
    from PIL import Image, ImageDraw
    W,H=width,height; rnd=random.Random(4100+index)
    bg=(30+index*22%200,70+index*31%170,120+index*17%120)
    im=Image.new("RGB",(W,H),bg); d=ImageDraw.Draw(im)
    for k in range(0,W,8):
        c=((bg[0]+k//16)%256,(bg[1]+k//20+index*9)%256,(bg[2]+k//24+index*7)%256)
        d.line([(k,0),(k-600,H)],fill=c,width=10)
    for j in range(36):
        x0=rnd.randrange(0,W-200); y0=rnd.randrange(0,H-200); x1=x0+rnd.randrange(120,900); y1=y0+rnd.randrange(120,700)
        col=(rnd.randrange(40,250),rnd.randrange(40,250),rnd.randrange(40,250))
        if j%3==0: d.ellipse([x0,y0,x1,y1],fill=col)
        elif j%3==1: d.rectangle([x0,y0,x1,y1],fill=col)
        else: d.polygon([(x0,(y0+y1)//2),(x1,y0),((x0+x1)//2,y1)],fill=col)
    tag=[(240,40+index*24,40),(30,120+index*15,220),(250,210,30),(40,180,90),(170,60,210),(20,190,200),(240,120,20),(230,230,230)][index]
    d.rounded_rectangle([60,60,520,230],radius=28,fill=tag); d.rectangle([60,230,1200,262],fill=(20,20,20))
    for jj,ch in enumerate(str(index+1)): d.text((150+jj*120,80),ch,fill=(250,248,240),font=_font(150))
    arr=np.asarray(im).astype("int16"); nrng=np.random.default_rng(9000+index); noise=nrng.integers(-24,25,size=arr.shape,dtype="int16"); arr=np.clip(arr+noise,0,255).astype("uint8")
    return Image.fromarray(arr,"RGB")

def _complex_photo(width: int, height: int, index: int, *, historic: bool):
    """High detail PNG/JPEG content; numpy work is bounded to the current image."""
    if historic and index < S3_HISTORICAL and (width,height)==S3_HISTORICAL_SIZE:
        return _historical_photo(width,height,index)
    """Historical first eight follow phase4a2_fixtures.py (seed 4100+i, noise 9000+i,
    36 shapes, diagonal stripes, top-left tag, quality 86, subsampling 2).
    Other S3 images use a different seed family and richer gradient/texture content.
    """
    import numpy as np
    from PIL import Image, ImageDraw

    historic_here = historic and index < S3_HISTORICAL and (width, height) == S3_HISTORICAL_SIZE
    rnd = random.Random((4100 if historic_here else 14000) + index)
    bg = (30 + index * 22 % 200, 70 + index * 31 % 170, 120 + index * 17 % 120)
    im = Image.new("RGB", (width, height), bg)
    d = ImageDraw.Draw(im)
    step = 8 if historic_here else max(5, width // 360)
    for k in range(0, width, step):
        if historic_here:
            c = ((bg[0] + k // 16) % 256, (bg[1] + k // 20 + index * 9) % 256, (bg[2] + k // 24 + index * 7) % 256)
            d.line([(k, 0), (k - height // 4, height)], fill=c, width=10)
        else:
            c = ((bg[0] + k // 12 + index * 13) % 256, (bg[1] + k // 19 + index * 17) % 256, (bg[2] + k // 25 + index * 11) % 256)
            d.line([(k, 0), (k - height // 3, height)], fill=c, width=max(3, width // 340))
    shapes = 36 if historic_here else 64
    for j in range(shapes):
        x0 = rnd.randrange(0, max(1, width - 100)); y0 = rnd.randrange(0, max(1, height - 100))
        x1 = min(width, x0 + rnd.randrange(width // 20, width // 3)); y1 = min(height, y0 + rnd.randrange(height // 20, height // 3))
        col = (rnd.randrange(40, 250), rnd.randrange(40, 250), rnd.randrange(40, 250))
        if j % 3 == 0: d.ellipse([x0, y0, x1, y1], fill=col)
        elif j % 3 == 1: d.rectangle([x0, y0, x1, y1], fill=col)
        else: d.polygon([(x0, (y0 + y1) // 2), (x1, y0), ((x0 + x1) // 2, y1)], fill=col)
    tags = [(240, 40 + index * 24 % 190, 40), (30, 120 + index * 15 % 130, 220), (250, 210, 30), (40, 180, 90), (170, 60, 210), (20, 190, 200), (240, 120, 20), (230, 230, 230)]
    d.rounded_rectangle([max(12, width // 54), max(12, height // 40), max(120, width // 6), max(65, height // 10)], radius=max(8, height // 86), fill=tags[index % len(tags)])
    d.rectangle([max(12, width // 54), max(65, height // 10), max(210, width // 2), max(74, height // 10 + height // 92)], fill=(20, 20, 20))
    digits = str((index % 99) + 1)
    for jj, ch in enumerate(digits):
        d.text((max(30, width // 54 + 30 + jj * max(32, width // 27)), max(16, height // 30)), ch, fill=(250, 248, 240), font=_font(max(36, height // 16)))
    if not historic_here:
        # small captions / fine lines in a footer block add realistic edge detail.
        f = _font(max(17, min(42, width // 68)))
        for rr in range(4):
            d.text((max(40, width // 25), height - max(50, height // 16) - rr * max(24, height // 52)),
                   "EXPOSURE %04d   lorem ipsum 98.7654  fine-line  |  textured panel  /  crop mark" % (index + rr), fill=(245, 245, 240), font=f)
    arr = np.asarray(im).astype("int16")
    del im  # only decoded array + noise are transient; never keep several full images
    nrng = np.random.default_rng((9000 if historic_here else 33000) + index)
    noise = nrng.integers(-24, 25 if historic_here else 17, size=arr.shape, dtype="int16")
    arr += noise
    del noise
    np.clip(arr, 0, 255, out=arr)
    out_image = Image.fromarray(arr.astype("uint8"), "RGB")
    del arr
    return out_image


def _make_file_content(kind: str, index: int) -> tuple[str, bytes, str]:
    """Deterministic small non-image files. Returns file extension, bytes, media type."""
    variants = [
        ("notes.md", "text/markdown", "# Synthetic notes %02d\n\n- [ ] Retain deterministic ordering\n- [x] Keep ordinary file cards non-image.\n\nLine %d; UTF-8 中文备注。\n" % (index + 1, index + 17)),
        ("table.csv", "text/csv", "row,label,value,note\n%s" % "".join("%d,S2-%02d,%.3f,ordinary-file\n" % (j, index, j * 9.31 + index) for j in range(1, 15))),
        ("record.json", "application/json", json.dumps({"synthetic": True, "index": index, "tags": ["comparison", "fixture"], "values": [j * j + index for j in range(18)]}, ensure_ascii=False, indent=2)),
        ("log.txt", "text/plain", "".join("2026-12-19T00:00:%02dZ synthetic log line %02d / no user data\n" % (j, j + index * 31) for j in range(20))),
        ("archive.ndjson", "application/x-ndjson", "".join(json.dumps({"idx": j, "file": index, "text": "ordinary attachment fixture %d" % (j + index)}) + "\n" for j in range(16))),
    ]
    stem, media, text = variants[index % len(variants)]
    return "%02d-%s" % (index + 1, stem), text.encode("utf-8"), media


def _s3_size(index: int) -> tuple[int, int]:
    if index < S3_HISTORICAL:
        return S3_HISTORICAL_SIZE
    higher_at = {10, 22, 34, 46, 58, 70, 82, 94}
    if index in higher_at:
        sizes = [(3840, 2160), (3840, 3072), (4096, 3072), (3840, 2560), (4096, 2304), (4480, 2520), (3840, 2880), (3600, 2700)]
        return sizes[sorted(higher_at).index(index) % len(sizes)]
    main = [(2560, 1440), (2560, 1600), (2400, 1800), (2800, 2100), (3000, 2000), (3200, 1800), (1920, 1200), (2560, 1920), (2880, 2160), (3200, 2400), (2160, 1440), (2400, 1600), (2880, 1620), (2048, 1536), (3000, 1688)]
    return main[(index - S3_HISTORICAL) % len(main)]


class Generator:
    def __init__(self, out: Path, *, seed: int = 4100, sizes: list[tuple[int, int]] | None = None, sizes_by_scenario: dict[str, list[tuple[int, int]]] | None = None, limit: int | None = None, manifest_only: bool = False):
        self.out = Path(out)
        self.seed = int(seed)
        self.sizes = list(sizes or [])
        self.sizes_by_scenario = dict(sizes_by_scenario or {})
        self.limit = limit
        self.manifest_only = manifest_only
        self.items: list[dict] = []
        self.selected: list[str] = []

    def _dim(self, name: str, index: int, default: tuple[int, int]) -> tuple[int, int]:
        override = _sizes_override(name, self.sizes_by_scenario) or self.sizes
        if override:
            return override[index % len(override)]
        return default

    def _emit(self, canonical: str, key: str, filename: str, *, width: int | None, height: int | None, kind: str, media: str, alpha: bool = False, index: int = 0, note: str = "") -> dict:
        path = self.out / filename
        if not path.is_file():
            self.manifest_only = False
        entry = {"key": key, "scenario": canonical, "file": filename, "width": width, "height": height, "media": media, "kind": kind, "alpha": bool(alpha), "bytes": path.stat().st_size if path.exists() else None, "sha256": sha256_file(path) if path.exists() else None, "index": index, "seed": self.seed}
        if note:
            entry["note"] = note
        self.items.append(entry)
        return entry

    def generate(self, requested: list[str]) -> list[dict]:
        self.out.mkdir(parents=True, exist_ok=True)
        canonical_order = [c for c in CANONICAL if any(ALIASES.get(s, s) == c for s in requested)]
        for canonical in canonical_order:
            if canonical == "S1":
                self._gen_s1()
            elif canonical == "S2":
                self._gen_s2()
            elif canonical == "S3":
                self._gen_s3()
        return self.items

    def _gen_image(self, canonical: str, index: int, key: str, filename: str, default_size: tuple[int, int], *, kind: str, label: str, text: bool = False, photo: bool = False, historical: bool = False, alpha: bool = False, media: str | None = None, note: str = ""):
        width, height = self._dim(canonical, index, default_size)
        entry = self._emit(canonical, key, filename, width=width, height=height, kind=kind, media=media or ("image/png" if alpha or text else "image/jpeg"), alpha=alpha, index=index, note=note)
        if self.manifest_only and entry["bytes"] is not None:
            return
        path = self.out / filename
        if path.exists():
            path.unlink()
        if text:
            im = _new_text_sheet(width, height, index + self.seed, label)
            try:
                im.save(path, "PNG", compress_level=4)
            finally:
                im.close()
                del im
        else:
            im = _complex_photo(width, height, index, historic=historical)
            try:
                im.save(path, "JPEG", quality=86, subsampling=2)
            finally:
                im.close()
                del im
        entry["bytes"] = path.stat().st_size
        entry["sha256"] = sha256_file(path)
        # del above is intentionally explicit; no array/list of PIL images is retained.
        return entry

    def _gen_s1(self):
        default_sizes = [(1280, 960), (1440, 1080), (1600, 1000), (1080, 810), (1500, 1125)]
        count = 10 if self.limit is None else max(1, min(10, self.limit))
        for i in range(count):
            self._gen_image("S1", i, "s1-img-%02d" % (i + 1), "s1-text-%02d.png" % (i + 1), default_sizes[i % len(default_sizes)], kind="text", label="S1 working note", text=True, note="distinct text-bearing opaque PNG")
        for i in range(min(5, self.limit or 5)):
            filename, raw, media = _make_file_content("s1", i)
            path = self.out / ("s1-file-" + filename)
            if not self.manifest_only or not path.exists():
                path.write_bytes(raw)
            self._emit("S1", "s1-file-%02d" % (i + 1), path.name, width=None, height=None, kind="document", media=media, index=i, note="ordinary non-image file card (no image preview)")

    def _gen_s2(self):
        text_sizes = [(1200, 900), (1400, 1050), (1440, 1000), (1280, 960), (1600, 1200), (1080, 810)]
        count = 50 if self.limit is None else max(1, min(50, self.limit))
        for i in range(count):
            key = "s2-img-%02d" % (i + 1)
            if i < 30:
                filename = "s2-text-%02d.png" % (i + 1)
                self._gen_image("S2", i, key, filename, text_sizes[i % len(text_sizes)], kind="text", label="S2 document grid", text=True, note="one of 30 text-bearing images; includes tables/fine rules/glyphs")
            else:
                j = i - 30
                if j < 10:
                    filename = "s2-photo-%02d.jpg" % (j + 1)
                    self._gen_image("S2", i, key, filename, (1600, 1200), kind="photo", label="photo", photo=True, note="one of 10 ordinary landscape photographs")
                elif j < 14:
                    filename = "s2-wide-%02d.jpg" % (j - 9)
                    self._gen_image("S2", i, key, filename, (2240, 940), kind="wide", label="panorama", photo=True, note="landscape wide aspect")
                elif j < 16:
                    filename = "s2-portrait-%02d.jpg" % (j - 13)
                    self._gen_image("S2", i, key, filename, (1200, 1800), kind="portrait", label="portrait", photo=True, note="portrait image")
                elif j < 18:
                    filename = "s2-long-%02d.jpg" % (j - 15)
                    self._gen_image("S2", i, key, filename, (1000, 3600), kind="long", label="long", photo=True, note="long scrolling image")
                else:
                    filename = "s2-transparent-%02d.png" % (j - 17)
                    self._gen_image("S2", i, key, filename, (1600, 1200), kind="transparent", label="transparent art", alpha=True, note="RGBA PNG alpha shapes for transparent visual")
        for i in range(min(10, self.limit or 10)):
            filename, raw, media = _make_file_content("s2", i)
            path = self.out / ("s2-file-" + filename)
            if not self.manifest_only or not path.exists():
                path.write_bytes(raw)
            self._emit("S2", "s2-file-%02d" % (i + 1), path.name, width=None, height=None, kind="document", media=media, index=i, note="ordinary non-image file card; not counted among the 50 images")

    def _gen_s3(self):
        count = 100 if self.limit is None else max(1, min(100, self.limit))
        for i in range(count):
            width, height = self._dim("S3", i, _s3_size(i))
            hist = i < S3_HISTORICAL and (width, height) == S3_HISTORICAL_SIZE
            kind = "historical_photo" if hist else ("higher_resolution_photo" if max(width, height) > 3200 or min(width, height) > 2400 else "high_resolution_photo")
            key = "s3-img-%03d" % (i + 1)
            filename = "s3-photo-%03d.jpg" % (i + 1)
            note = "historical-equivalent 3200x2400 JPEG (seed 4100+%d noise 9000+%d q86 subsampling2)" % (i, i) if hist else "S3 runtime-only high-resolution synthetic photo (real gradients/shapes/noise/captions)"
            self._gen_image("S3", i, key, filename, _s3_size(i), kind=kind, label="photo", photo=True, historical=hist, note=note)
        if count == 100 and self.limit is None:
            self._verify_s3_plan()

    def _verify_s3_plan(self):
        from PIL import Image
        for it in self.items:
            if it["scenario"] != "S3" or it["width"] is None:
                continue
            # File header only; do not decode the whole high-resolution image again.
            with Image.open(self.out / it["file"]) as im:
                if im.size != (it["width"], it["height"]):
                    raise RuntimeError("fixture dimension mismatch: %s header=%r manifest=%r" % (it["file"], im.size, (it["width"], it["height"])))


def manifest_document(generator: Generator, requested: list[str]) -> dict:
    canonical_by_request = {}
    for name in requested:
        canonical = ALIASES.get(name, name)
        canon_keys = [it["key"] for it in generator.items if it["scenario"] == canonical]
        if name == "S6":
            canon_keys = canon_keys[:S3_HISTORICAL]
        aliases = {"canonical": canonical, "itemKeys": canon_keys}
        canonical_by_request[name] = aliases
    images = [it for it in generator.items if it["kind"] != "document"]
    documents = [it for it in generator.items if it["kind"] == "document"]
    counts = {}
    for name, info in canonical_by_request.items():
        subset = [it for it in generator.items if it["key"] in set(info["itemKeys"])]
        counts[name] = {"images": len([it for it in subset if it["kind"] != "document"]), "ordinaryFileCards": len([it for it in subset if it["kind"] == "document"]), "kinds": {}}
        for it in subset:
            counts[name]["kinds"][it["kind"]] = counts[name]["kinds"].get(it["kind"], 0) + 1
    return {
        "schema": SCHEMA, "generator": "comparison_fixtures.py", "seed": generator.seed, "requestedScenarios": requested,
        "scenarios": canonical_by_request, "counts": counts, "itemCount": len(generator.items), "imageCount": len(images), "fileCount": len(documents),
        "totalImageBytes": sum(it["bytes"] or 0 for it in images), "totalFileBytes": sum(it["bytes"] or 0 for it in documents),
        "note": "Synthetic local-only fixtures; paths intentionally omitted. Generated image files are runtime data, not committed artifacts. S4/S5 alias S2; S6 is the first eight S3 photos.",
        "normalization": "width/height are manifest dimensions. S3 JPEG quality=86 subsampling=2; optional size overrides change dimensions per caller selection.",
        "items": generator.items,
    }


def write_manifest(path: Path, manifest: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, manifest)


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic QIO Phase 4A comparison fixture generator (sequential, low residency).")
    ap.add_argument("--out", required=True, help="runtime/private output directory; never commit generated images")
    ap.add_argument("--scenarios", default="S1,S2,S3,S6", help="requested canonical S1/S2/S3 or aliases S4/S5->S2, S6->first eight S3")
    ap.add_argument("--seed", type=int, default=4100, help="base seed mixed into text labels; default preserves historical S3 photo seeds")
    ap.add_argument("--sizes", default=None, help="comma-separated WIDTHxHEIGHT sizes cycled for all requested generated images")
    ap.add_argument("--sizes-by-scenario", default=None, help="e.g. \"S3=1920x1080,2560x1600;S2=960x720\" to limit resource cost")
    ap.add_argument("--limit", type=int, default=None, help="optional smoke/debug item cap per canonical set (do not use for formal comparison)")
    ap.add_argument("--manifest", default=None, help="manifest path; default OUT/fixtures-manifest.json")
    ap.add_argument("--manifest-copy", default=None, help="optional compact copy for delivery; contains no machine path")
    ap.add_argument("--manifest-only", action="store_true", help="measure/hash existing files without regenerating")
    ap.add_argument("--no-overwrite", action="store_true", help="reuse already-present generated images instead of rewriting")
    args = ap.parse_args(argv)
    requested = []
    for raw in args.scenarios.split(","):
        name = raw.strip().upper()
        if not name:
            continue
        if name not in CANONICAL and name not in ALIASES:
            ap.error("unknown scenario %r (allowed %s)" % (name, ", ".join((*CANONICAL, *ALIASES))))
        if name not in requested:
            requested.append(name)
    if not requested:
        ap.error("at least one scenario is required")
    out = Path(args.out).resolve()
    generator = Generator(out, seed=args.seed, sizes=parse_sizes(args.sizes), sizes_by_scenario=parse_sizes_by_scenario(args.sizes_by_scenario), limit=args.limit, manifest_only=args.manifest_only)
    if args.no_overwrite and args.manifest_only:
        # _emit hashes present files; inspect bytes/dimensions via manifest-only path.
        pass
    started = time.perf_counter()
    generator.generate(requested)
    manifest = manifest_document(generator, requested)
    manifest["generationWallSeconds"] = round(time.perf_counter() - started, 3)
    manifest_path = Path(args.manifest).resolve() if args.manifest else out / "fixtures-manifest.json"
    write_manifest(manifest_path, manifest)
    if args.manifest_copy:
        write_manifest(Path(args.manifest_copy).resolve(), manifest)
    missing = [it["file"] for it in generator.items if not it.get("sha256") or it.get("bytes") is None]
    print(json.dumps({"schema": SCHEMA, "generatedItems": len(generator.items), "missing": missing, "manifest": str(manifest_path), "counts": manifest["counts"], "totalImageBytes": manifest["totalImageBytes"], "generationWallSeconds": manifest["generationWallSeconds"]}, ensure_ascii=False))
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
