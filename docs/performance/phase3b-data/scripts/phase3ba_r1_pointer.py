"""Agent A R1 real-browser interaction evidence on a production dist.
Serves the real built app from --dist against an isolated in-process HTTP fixture
(no backend DB, no real user data, no model calls), opens it in Edge/Chromium headless
via Playwright, drives REAL mouse/keyboard input and records server writes, DOM and
screenshots. No production internals are called or patched to simulate success.

Usage:
  py -3.12 phase3ba_r1_pointer.py --dist <dist> --tag S --out <dir> [--scenarios click,drag,dblclick]
"""
from __future__ import annotations
import argparse, asyncio, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase3b_e_visual import (BOARD_ID, STAMP, State, serve, open_page, find_edge, make_card)

# Scenarios: name -> (scale, gesture)
GESTURES = ["click", "ctrlclick", "shiftclick", "drag", "dblclick", "blankclick", "blankdblclick"]

def fixture(scale=0.25, far=False):
    cards = [
        {"id": "c0001", "kind": "text", "x": 120, "y": 130, "w": 300, "h": 200,
         "content": "test the board", "meta": {}, "checked": False, "hidden": False,
         "participation": "included", "version": 1, "folded": False, "bookmarked": False,
         "deleted": False, "createdAt": STAMP, "updatedAt": STAMP},
        {"id": "c0002", "kind": "text", "x": 520, "y": 130, "w": 300, "h": 200,
         "content": "second card for multi-select", "meta": {}, "checked": False, "hidden": False,
         "participation": "included", "version": 1, "folded": False, "bookmarked": False,
         "deleted": False, "createdAt": STAMP, "updatedAt": STAMP},
    ]
    if far:
        # Far-away card only used to make the legal View All fit enter the <25% range.
        cards.append(make_card(90, content="far anchor", x=20000, y=10000, w=300, h=200))
    return {"boardId": BOARD_ID, "seq": 3, "updatedAt": STAMP, "cards": cards, "groups": [], "links": [],
            "selection": [], "participationVersion": 1}

READ_JS = r'''
() => {
  const vp = document.querySelector(".board-viewport");
  const vr = vp ? vp.getBoundingClientRect() : null;
  const lite = document.querySelector('canvas[data-im="board-lite-canvas"]');
  const lr = lite ? lite.getBoundingClientRect() : null;
  const cards = [...document.querySelectorAll('article[data-im="card"]')].map(e => {
    const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return {id: e.getAttribute("data-card-id"), state: e.getAttribute("data-card-state"),
      editing: e.classList.contains("editing") || e.getAttribute("data-card-state") === "editing",
      selected: e.classList.contains("selected"), x: r.left, y: r.top, w: r.width, h: r.height,
      display: cs.display, visibility: cs.visibility};
  });
  const surface = document.querySelector(".board-surface");
  const tr = surface ? getComputedStyle(surface).transform : "";
  let view = null; const m = /matrix\(([^)]+)\)/.exec(tr || "");
  if (m) { const v = m[1].split(",").map(Number); if (v.length >= 6) view = {x: v[4], y: v[5], scale: v[0]}; }
  const editable = [...document.querySelectorAll('[contenteditable="true"], textarea')].map(e => {
    return {tag: e.tagName, im: e.getAttribute("data-im"), active: document.activeElement === e,
      aria: e.getAttribute("aria-label") || "", text: (e.innerText || e.value || "").slice(0, 80)};
  });
  const toolbarOwner = [...document.querySelectorAll('[data-im="card-toolbar"]')].map(e => ({
    card: e.getAttribute("data-card-id") || (e.closest("[data-card-id]") || {}).getAttribute?.("data-card-id") || null,
    rect: (() => { const r=e.getBoundingClientRect(); return {x:r.left,y:r.top,w:r.width,h:r.height}; })()
  }));
  const active = document.activeElement;
  return {
    vp: vr ? {x: vr.left, y: vr.top, w: vr.width, h: vr.height} : null,
    lite: lite ? {x: lr.left, y: lr.top, w: lr.width, h: lr.height, painted: Number(lite.getAttribute("data-li-card-count")),
      pointerEvents: getComputedStyle(lite).pointerEvents, width: lite.width, height: lite.height} : null,
    surface: tr, view, domCards: cards, domCardCount: cards.length,
    editableCount: editable.length, editable: editable.filter(e => e.active),
    activeTag: active ? active.tagName : null, activeIm: active ? (active.getAttribute && active.getAttribute("data-im")) : null,
    activeCard: active && active.closest ? (active.closest("article[data-im='card']") || {}).getAttribute?.("data-card-id") || null : null,
    toolbar: toolbarOwner,
    notice: (document.querySelector('[data-im="canvas-notice"]') || {}).innerText || "",
    htmlNodes: document.querySelectorAll("*").length,
    url: location.href
  };
}
'''

def parse_view(dom):
    return dom.get("view")

async def wait_board_ready(page, timeout_ms=15000):
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        try:
            ready = await page.evaluate("() => { const vp=document.querySelector('.board-viewport'); const surf=document.querySelector('.board-surface'); const lite=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); const cards=document.querySelectorAll('article[data-im=\"card\"]').length; const painted=lite ? Number(lite.getAttribute('data-li-card-count') || 0) : 0; return !!(vp && surf && lite && (cards > 0 || painted > 0)); }")
            if ready:
                return True
        except Exception:
            pass
        await page.wait_for_timeout(250)
    return False

async def scenario(pw, browser, dist: Path, outdir: Path, tag: str, name: str, scale: float, gesture: str, viewall: bool=False) -> dict:
    st = State(); st.state = fixture()
    shot_prefix = outdir / "screenshots" / f"{tag}-{name}"
    shot_prefix.parent.mkdir(parents=True, exist_ok=True)
    with serve(dist, st) as url:
        # 与 phase3b_e_visual 同一约定：localStorage 的视野缓存由 init script 在首个脚本前注入；
        # CSS/JS 暖启动后等待真实板面 / 轻量画布出现，避免固定 sleep 在慢机器上误判为空 DOM。
        ctx, page, errs = await open_page(pw, browser, url, (200, 110, scale), (1280, 720), wait_ms=3500)
        row = {"tag": tag, "scenario": name, "gesture": gesture, "requestedScale": scale, "viewall": viewall,
               "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        try:
            row["ready"] = await wait_board_ready(page)
            await page.wait_for_timeout(1600)
            if viewall:
                await page.locator('[data-im="view-all"]').first.click(timeout=3000)
                await page.wait_for_timeout(800)
            dom0 = await page.evaluate(READ_JS)
            row["before"] = dom0
            row["beforeState"] = json.loads(json.dumps(st.state))
            await page.screenshot(path=str(shot_prefix) + "-before.png")
            view = parse_view(dom0)
            vp = dom0["vp"]
            row["view"] = view
            if not view or not vp:
                row["error"] = "no view/vp"; return row
            # Target card screen point (card body interior: 40% x, 55% y)
            sc = view["scale"]
            def screen(card, fx, fy):
                return [vp["x"] + view["x"] + (card["x"] + card["w"] * fx) * sc,
                        vp["y"] + view["y"] + (card["y"] + card["h"] * fy) * sc]
            c1 = {"x": 120, "y": 130, "w": 300, "h": 200}; c2 = {"x": 520, "y": 130, "w": 300, "h": 200}
            p1 = screen(c1, 0.50, 0.55); p2 = screen(c2, 0.50, 0.55)
            row["points"] = {"c1": p1, "c2": p2}
            mods = []
            if gesture == "click":
                await page.mouse.click(p1[0], p1[1])
            elif gesture == "ctrlclick":
                await page.keyboard.down("Control"); await page.mouse.click(p1[0], p1[1]); await page.keyboard.up("Control")
            elif gesture == "shiftclick":
                await page.keyboard.down("Shift"); await page.mouse.click(p1[0], p1[1]); await page.keyboard.up("Shift")
            elif gesture == "ctrlclick2":
                await page.mouse.click(p1[0], p1[1])
                await page.wait_for_timeout(120)
                await page.keyboard.down("Control"); await page.mouse.click(p2[0], p2[1]); await page.keyboard.up("Control")
            elif gesture == "drag":
                await page.mouse.move(p1[0], p1[1]); await page.mouse.down()
                for i in range(1, 11):
                    await page.mouse.move(p1[0] + i * 4, p1[1] + i * 2)
                    await page.wait_for_timeout(16)
                await page.mouse.up()
            elif gesture == "dblclick":
                await page.mouse.dblclick(p1[0], p1[1])
            elif gesture == "blankclick":
                blank = [vp["x"] + vp["w"] - 80, vp["y"] + vp["h"] - 120]
                row["blank"] = blank
                if view["x"] + (0) * sc > 0:
                    await page.mouse.click(blank[0], blank[1])
                else:
                    await page.mouse.click(blank[0], blank[1])
            elif gesture == "blankdblclick":
                blank = [vp["x"] + vp["w"] - 100, vp["y"] + vp["h"] - 150]
                row["blank"] = blank
                await page.mouse.dblclick(blank[0], blank[1])
            await page.wait_for_timeout(700)
            dom1 = await page.evaluate(READ_JS)
            row["after"] = dom1
            await page.screenshot(path=str(shot_prefix) + "-after.png")
            # settle to capture any delayed autosave
            await page.wait_for_timeout(1300)
            row["finalState"] = json.loads(json.dumps(st.state))
            row["serverWrites"] = json.loads(json.dumps(st.saved, default=str))
            row["errors"] = errs[:]
            row["afterSettled"] = await page.evaluate(READ_JS)
            await page.screenshot(path=str(shot_prefix) + "-settled.png")
        except Exception as ex:
            row["exception"] = repr(ex)
            try: await page.screenshot(path=str(shot_prefix) + "-error.png")
            except Exception: pass
            row["errors"] = errs[:]
        finally:
            await ctx.close()
        return row

async def run(dist: Path, out: Path, tag: str, names):
    from playwright.async_api import async_playwright
    out.mkdir(parents=True, exist_ok=True)
    edge = find_edge()
    result = {"meta": {"tag": tag, "dist": str(dist.resolve()), "browser": "msedge headless (Playwright, real mouse/keyboard input)",
                       "platform": sys.platform, "python": sys.version.split()[0], "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}, "rows": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=edge, headless=True, args=["--no-first-run", "--disable-dev-shm-usage"])
        result["meta"]["browserVersion"] = browser.version
        for name in names:
            parts = name.split(":"); gen = parts[0]; scale = float(parts[1]) if len(parts) > 1 else 0.25
            viewall = len(parts) > 2 and parts[2] == "viewall"
            row = await scenario(pw, browser, dist, out, tag, name.replace(":", "_"), scale, gen, viewall)
            result["rows"].append(row)
            print(tag, name, "view", row.get("view"), "dom", row.get("after", {}).get("domCardCount"), "sel", (row.get("finalState") or {}).get("selection"),
                  "writes", len(row.get("serverWrites") or []), "cards", len((row.get("finalState") or {}).get("cards", [])), "errs", len(row.get("errors") or []), row.get("exception", ""), flush=True)
        await browser.close()
    (out / f"{tag}-r1-browser.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    return result

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--tag", default="S")
    ap.add_argument("--scenarios", default="click:0.25,drag:0.25,dblclick:0.25,click:0.4,drag:0.4,dblclick:0.4,click:1.0,drag:1.0,dblclick:1.0")
    a = ap.parse_args()
    r = asyncio.run(run(a.dist, a.out, a.tag, [s.strip() for s in a.scenarios.split(",") if s.strip()]))
    print(json.dumps({"rows": len(r["rows"]), "out": str(a.out)}, ensure_ascii=False))