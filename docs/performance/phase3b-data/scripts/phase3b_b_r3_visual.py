"""Agent B R3 visual evidence harness (real production build, real screenshots).

For each scale 150/100/75/60/55/50/45/44/40/35/30/25/20/15/10% and 查看全部:
  - opens the real built app (frontend/dist) with an isolated in-memory fixture, persisted view
    set through the app's own localStorage view format (same path the app restores on load);
  - captures a real PNG screenshot, DOM card rects/states, real Canvas2D draw calls (fillText)
    and real pixel samples inside each card;
  - builds a contact sheet from the real screenshots for visual reading (no synthetic frames).
Also records a continuous wheel zoom-out process (100% → 25% floor) screenshots, and threshold
handoff pairs 55↔45, 45↔55, 40↔25, 20↔15, 15↔20.

Usage:
  py -3.12 phase3b_b_r3_visual.py --dist frontend/dist --out <evidence dir> --label T [--s-dist <S dist>]
"""
from __future__ import annotations
import argparse, asyncio, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase3b_b_closeout_browser as base
from PIL import Image, ImageDraw
import numpy as np

SCALES = [1.5, 1.0, 0.75, 0.6, 0.55, 0.5, 0.45, 0.44, 0.4, 0.35, 0.3, 0.25, 0.2, 0.15, 0.1]
SIZE = (1440, 860)
OBSERVE_JS = r"""
(() => {
  if (window.__p3bbObserved) return;
  window.__p3bbObserved = true;
  window.__p3bbCalls = [];
  const orig = CanvasRenderingContext2D.prototype;
  for (const name of ["fillText","fillRect","drawImage","fill"]) {
    const d = Object.getOwnPropertyDescriptor(orig, name);
    if (d && typeof d.value === "function") {
      const fn = d.value;
      Object.defineProperty(orig, name, { configurable: true, value: function(...args) {
        try {
          const canvas = this.canvas ? this.canvas.getAttribute("data-im") : null;
          if (canvas === "board-lite-canvas") {
            const m = typeof this.getTransform === "function" ? this.getTransform() : null;
            let world = null;
            if (m && name === "fillText" && args.length >= 3) world = [m.a * Number(args[1]) + m.c * Number(args[2]) + m.e, m.b * Number(args[1]) + m.d * Number(args[2]) + m.f];
            window.__p3bbCalls.push({ t: performance.now(), op: name, a0: typeof args[0] === "string" ? args[0].slice(0, 80) : (args[0] && args[0].constructor ? args[0].constructor.name : "?"), x: Number(args[1]), y: Number(args[2]), w: Number(args[3]), h: Number(args[4]), world, alpha: this.globalAlpha, font: this.font });
            if (window.__p3bbCalls.length > 8000) window.__p3bbCalls.splice(0, 3000);
          }
        } catch (e) {}
        return fn.apply(this, args);
      }});
    }
  }
})();
"""


def view_for_scale(scale: float, target_id: str | None = None):
    if target_id == "b01":
        # centre the headed text card (410,40,420,280) in the viewport at large scales
        wx, wy = 410 + 210, 40 + 140
        return (SIZE[0] / 2 - wx * scale, SIZE[1] / 2 - wy * scale, scale)
    if target_id == "b06":
        wx, wy = 780 + 180, 320 + 110
        return (SIZE[0] / 2 - wx * scale, SIZE[1] / 2 - wy * scale, scale)
    if target_id == "all":
        # fit the whole fixture (world 20..1900 x 20..850) into the viewport
        wx, wy = 960, 420
        return (SIZE[0] / 2 - wx * scale, SIZE[1] / 2 - wy * scale, scale)
    # default: show the left board region b00..b03 at the top
    wx, wy = 800, 380
    return (SIZE[0] / 2 - wx * scale, SIZE[1] / 2 - wy * scale, scale)


async def capture_scale(browser, dist: Path, outdir: Path, scale: float, target_id: str | None, tag: str, label: str, use_viewall=False, extra_js=None):
    state = base.State(); state.state = base.fixture_main()
    with base.serve(dist, state) as url:
        ctx, page, errs = await base.open_page(browser, url, view_for_scale(scale, target_id), SIZE)
        try:
            await page.add_init_script(OBSERVE_JS)
            await page.reload(wait_until="domcontentloaded")
            # Wait for the real app to finish booting and mount the board cards (the loading
            # screen "正在启动 QIO" must never end up in an evidence screenshot).
            for _ in range(80):
                ready = await page.evaluate("() => document.querySelectorAll('article[data-im=\"card\"]').length")
                if ready and ready > 0:
                    break
                await page.wait_for_timeout(150)
            await page.wait_for_timeout(1200)
            if use_viewall:
                clicked = False
                for sel in ['[data-im="view-all"]', '[data-testid="view-all"]', 'button:has-text("查看全部")']:
                    loc = page.locator(sel)
                    try:
                        if await loc.count() > 0:
                            await loc.first.click(timeout=2500)
                            clicked = True
                            break
                    except Exception as ex:
                        errs.append("viewall-click:" + str(ex)[:160])
                if not clicked:
                    await page.evaluate("() => window.dispatchEvent(new CustomEvent('qio:interactive:view-all'))")
                await page.wait_for_timeout(800)
            if extra_js:
                await page.evaluate(extra_js)
                await page.wait_for_timeout(600)
            await page.wait_for_timeout(350)
            shot = outdir / (tag + ".png")
            png = await page.screenshot(path=str(shot))
            dom = await page.evaluate(base.R2_JS)
            arts = await page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('article[data-im="card"]')].map(e => { const r=e.getBoundingClientRect(); return [e.getAttribute('data-card-id'), {x:r.left,y:r.top,w:r.width,h:r.height,state:e.getAttribute('data-card-state'),text:e.innerText.slice(0,160)}]; }))""")
            calls = await page.evaluate("() => { const c=window.__p3bbCalls || []; return c.splice(0, c.length); }")
            from PIL import Image as PILImage
            img = PILImage.open(shot).convert("RGB")
            arr = np.asarray(img).astype(np.int16)
            # Per-card real pixel samples from actual DOM screen rect (Vue) or expected world rect (lite).
            samples = {}
            v = dom.get("view") or {}
            sc = v.get("scale") or scale; vx = v.get("x") or 0; vy = v.get("y") or 0
            vr = dom.get("vp") or {"x": 0, "y": 0, "w": SIZE[0], "h": SIZE[1]}
            cards = {c["id"]: c for c in (state.state or {}).get("cards", [])}
            for cid, card in cards.items():
                rect = arts.get(cid)
                if rect is None:
                    if sc <= 0.55 or True:
                        rect = {"x": vr["x"] + (card["x"] * sc + vx), "y": vr["y"] + (card["y"] * sc + vy), "w": card["w"] * sc, "h": card["h"] * sc}
                    else:
                        continue
                x0 = max(0, int(round(rect["x"]))); y0 = max(0, int(round(rect["y"])))
                x1 = min(img.width, int(round(rect["x"] + rect["w"]))); y1 = min(img.height, int(round(rect["y"] + rect["h"])))
                if x1 - x0 < 3 or y1 - y0 < 3:
                    samples[cid] = {"offscreen": True}
                    continue
                crop = arr[y0:y1, x0:x1]
                med = np.median(crop.reshape(-1, 3), axis=0)
                delta = np.max(np.abs(crop - med), axis=2)
                # top band (header/title) luminance-ish diff + bottom band
                hgt = y1 - y0
                top = crop[: max(1, min(hgt, max(6, int(hgt * 0.26))))]
                top_delta = np.max(np.abs(top - np.median(top.reshape(-1, 3), axis=0)), axis=2)
                samples[cid] = {"rect": [x0, y0, x1 - x0, y1 - y0], "nonBgPixels": int((delta > 14).sum()), "nonBgFraction": round(float((delta > 14).mean()), 4),
                                 "topBandNonBgPixels": int((top_delta > 14).sum()), "topBandMaxDelta": int(top_delta.max()), "coloredPixels": int(((crop.max(axis=2) - crop.min(axis=2)) > 30).sum()),
                                 "uniqueColors": int(len(np.unique(crop.reshape(-1, 3), axis=0)))}
            texts = [c["a0"] for c in calls if c["op"] == "fillText"]
            return {"tag": tag, "scale": scale, "target": target_id or "default", "view": dom.get("view"), "screenshot": str(shot), "dom": dom, "articles": arts, "samples": samples,
                    "paintedCardIds": dom.get("domCardIds"), "liteCount": dom.get("liteCanvas"), "canvasFillTexts": texts[:120], "canvasTextCount": len(texts), "canvasDrawImages": sum(1 for c in calls if c["op"] == "drawImage"),
                    "errors": errs[:], "savedWrites": len(state.saved), "requests": len(state.requests)}
        finally:
            await ctx.close()


def make_sheet(images: list[tuple[str, Path]], out: Path, cols: int = 3, tile_w: int = 520):
    tiles = []
    for title, p in images:
        im = Image.open(p).convert("RGB")
        h = int(im.height * tile_w / im.width)
        tile = im.resize((tile_w, h), Image.LANCZOS)
        canvas = Image.new("RGB", (tile_w, h + 26), (20, 20, 26))
        canvas.paste(tile, (0, 26))
        ImageDraw.Draw(canvas).text((8, 6), title, fill=(235, 235, 240))
        tiles.append(canvas)
    if not tiles:
        return
    tw, th = tiles[0].size
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * th), (12, 12, 16))
    for i, t in enumerate(tiles):
        sheet.paste(t, ((i % cols) * tw, (i // cols) * th))
    sheet.save(out)


async def run(dist: Path, outdir: Path, label: str, s_dist: Path | None):
    from playwright.async_api import async_playwright
    outdir.mkdir(parents=True, exist_ok=True)
    shots = outdir / "shots"; shots.mkdir(exist_ok=True)
    result = {"meta": {"startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "dist": str(dist.resolve()), "label": label, "engine": "edge/chromium headless (NOT Tauri WebView2)", "fixture": "isolated in-memory API fixture", "size": list(SIZE)}, "scales": [], "handoff": [], "continuous": []}
    import os as _os
    quick = bool(_os.environ.get("P3BB_QUICK"))
    cont_only = bool(_os.environ.get("P3BB_CONTINUOUS_ONLY"))
    keyframes = bool(_os.environ.get("P3BB_KEYFRAMES"))
    scales = [1.5, 1.0, 0.55, 0.45, 0.4, 0.25, 0.15, 0.1] if quick else SCALES
    if keyframes:
        scales = [0.44, 0.25, 0.15]
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=base.find_edge(), headless=True, args=["--no-first-run", "--disable-dev-shm-usage"])
        try:
            # 1) exact acceptance scales on the whole fixture and on the key cards
            for scale in ([] if cont_only else scales):
                pct = int(round(scale * 100))
                if keyframes:
                    targets = [(None, "board-%03d" % pct)] + ([("b01", "headed-%03d" % pct)] if pct == 40 else []) + ([("b06", "image-%03d" % pct)] if pct == 25 else [])
                else:
                    targets = [(None, "board-%03d" % pct)] if quick else [(None, "board-%03d" % pct), ("b01", "headed-%03d" % pct), ("b06", "image-%03d" % pct)]
                for target, tag in targets:
                    if scale < 0.25 and target is not None:
                        continue
                    row = await capture_scale(browser, dist, shots, scale, target, "%s-%s" % (label, tag), label)
                    result["scales"].append(row)
                    print(label, tag, "scale", row["view"], "lite", (row["liteCount"] or {}).get("painted"), "texts", row["canvasTextCount"], "errs", len(row["errors"]), flush=True)
            # 2) 查看全部 via the real toolbar entry
            if not cont_only:
                row = await capture_scale(browser, dist, shots, 1.0, "all", "%s-viewall" % label, label, use_viewall=True)
                row["tag"] = "viewall"
                result["scales"].append(row)
                print(label, "viewall", row["view"], "lite", (row["liteCount"] or {}).get("painted"), "errs", len(row["errors"]), flush=True)
            # 3) threshold handoff pairs: persisted views before/after each boundary
            pairs = [(0.45, 0.44), (0.40, 0.25), (0.20, 0.15)] if (quick or keyframes) else [(0.55, 0.45), (0.45, 0.55), (0.40, 0.25), (0.25, 0.40), (0.20, 0.15), (0.15, 0.20), (0.60, 0.44), (0.44, 0.60)]
            for a_s, b_s in ([] if cont_only else pairs):
                for scale in (a_s, b_s):
                    row = await capture_scale(browser, dist, shots, scale, None, "%s-handoff-%03d" % (label, int(round(scale * 100))), label)
                    row["pair"] = "%d->%d" % (int(round(a_s * 100)), int(round(b_s * 100)))
                    result["handoff"].append(row)
            # 4) continuous real wheel zoom-out process (100% → 25% wheel floor), capturing frames.
            state = base.State(); state.state = base.fixture_main()
            with base.serve(dist, state) as url:
                ctx, page, errs = await base.open_page(browser, url, view_for_scale(1.0, None), SIZE)
                try:
                    await page.add_init_script(OBSERVE_JS); await page.reload(wait_until="domcontentloaded")
                    for _ in range(80):
                        ready = await page.evaluate("() => document.querySelectorAll('article[data-im=\"card\"]').length")
                        if ready and ready > 0:
                            break
                        await page.wait_for_timeout(150)
                    await page.wait_for_timeout(1200)
                    step = 0
                    # Wheel over the EMPTY top-left corner of the board viewport so the wheel zooms
                    # the board (over a card body it would scroll that card instead).
                    _vp = await page.evaluate("() => { const r=document.querySelector('.board-viewport').getBoundingClientRect(); return {x:r.left,y:r.top}; }")
                    for _ in range(44):
                        await page.mouse.move(_vp["x"] + 14, _vp["y"] + 14)
                        await page.mouse.wheel(0, 90)
                        await page.wait_for_timeout(90)
                        d = await page.evaluate(base.R2_JS)
                        if _ % 3 == 0:
                            shot = shots / ("%s-continuous-%02d.png" % (label, step))
                            await page.screenshot(path=str(shot))
                            result["continuous"].append({"step": step, "screenshot": str(shot), "view": d.get("view"), "lite": d.get("liteCanvas"), "cards": {k: (v.get("state"), v.get("host")) for k, v in d["cards"].items()}})
                            step += 1
                        if (d.get("view") or {}).get("scale", 1) <= 0.2501:
                            break
                    result["continuousErrors"] = errs[:]
                finally:
                    await ctx.close()
        finally:
            await browser.close()
    (outdir / ("b-visual-%s.json" % label)).write_text(json.dumps(result, ensure_ascii=False, indent=2, default=lambda o: str(o)), encoding="utf8")
    # contact sheets from real screenshots
    for name, files in [
        ("sheet-board", [("%d%%" % int(round(r["scale"] * 100)), Path(r["screenshot"])) for r in result["scales"] if r["tag"].startswith(label + "-board-")]),
        ("sheet-headed", [("%d%%" % int(round(r["scale"] * 100)), Path(r["screenshot"])) for r in result["scales"] if r["tag"].startswith(label + "-headed-")]),
        ("sheet-image", [("%d%%" % int(round(r["scale"] * 100)), Path(r["screenshot"])) for r in result["scales"] if r["tag"].startswith(label + "-image-")]),
        ("sheet-continuous", [(("%.1f%%" % (c["view"]["scale"] * 100)) if (c.get("view") or {}).get("scale") else "?", Path(c["screenshot"])) for c in result["continuous"]]),
    ]:
        if files:
            make_sheet(files, outdir / (name + "-" + label + ".png"))
    return result


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--label", default="T")
    ap.add_argument("--s-dist", type=Path, default=None)
    a = ap.parse_args()
    r = await run(a.dist, a.out, a.label, a.s_dist)
    print(json.dumps({"scales": len(r["scales"]), "handoff": len(r["handoff"]), "continuous": len(r["continuous"])}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
