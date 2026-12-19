# -*- coding: utf-8 -*-
"""Phase 4A2 real-browser B/T probe (Lead core runner).

Uses runtime.py + instrument.py (isolated real uvicorn backend per version, real production dist,
real Edge/Playwright, runtime-only backend hook + read-only browser observer). No production code change.
Scenarios: A-empty, A-ready, B, C, E (100% -> ~29% -> 100% twice); D/F/G/H can be added by passing --scenarios.
"""
from __future__ import annotations
import argparse, datetime, hashlib, json, math, os, re, shutil, statistics, sys, time, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a2_runtime as rt
import phase4a2_instrument as inst
from playwright.sync_api import sync_playwright

VIEWPORT = (1656, 1026); DPR = 1
PIL_PY = r"C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe"
DEFAULT_OUT = Path(r"D:\qio-dev\QIO_Phase4A2_Acceptance\probe-core-1")

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")

def board_state_payload(board_id, seq, cards):
    return {"boardId": board_id, "seq": int(seq), "updatedAt": "2026-12-19T00:00:00.000Z", "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}

def image_card(cid, aid, x, y, w=260, h=195, *, display=None, version="v1", size=0):
    meta = {"name": "fixture-%s.jpg" % aid, "file": {"name": "fixture-%s.jpg" % aid, "attachmentId": aid, "size": size}}
    if display: meta["display"] = display
    ts = "2026-10-15T00:00:00.000Z"
    return {"id": cid, "kind": "file", "content": "", "x": x, "y": y, "w": w, "h": h, "checked": False, "hidden": False, "folded": False, "bookmarked": False, "deleted": False, "createdAt": ts, "updatedAt": ts, "meta": meta, "checkedAt": None, "bookmarkedAt": None}

def text_card(cid, x, y, idx):
    ts = "2026-10-15T00:00:00.000Z"
    return {"id": cid, "kind": "text", "content": "备注 %03d：Phase 4A2 probe filler card; filler text keeps virtualized rows in view while panning." % idx, "x": x, "y": y, "w": 260, "h": 120, "checked": False, "hidden": False, "folded": False, "bookmarked": False, "deleted": False, "createdAt": ts, "updatedAt": ts, "meta": {}, "checkedAt": None, "bookmarkedAt": None}

def build_cards(up, scenario):
    """Cards reference real uploaded attachment ids. All 8 images 260x195 in 4x2 grid fully visible at 100%."""
    keys = ["img%02d" % (i+1) for i in range(8)]
    def _meta(k):
        v = up[k]
        if isinstance(v, dict): return v
        return {"attachmentId": v, "name": "fixture-%s.jpg" % v, "size": 0}
    if scenario in ("A-empty", "A-ready"):
        a0 = _meta(keys[0]); aid = a0["attachmentId"]
        # 8 cards all referencing the same attachment, 4x2 fully visible
        cards = [image_card("a-%d" % (i+1), aid, 60 + (i % 4) * 296, 70 + (i // 4) * 225, display={"width": a0.get("displayWidth", 3200), "height": a0.get("displayHeight", 2400), "aspectRatio": round(a0.get("displayWidth", 3200) / a0.get("displayHeight", 2400), 6)}, size=a0.get("size", 0)) for i in range(8)]
        return cards
    cards = []
    for i, k in enumerate(keys):
        m = _meta(k)
        cards.append(image_card("img-%d" % (i+1), m["attachmentId"], 60 + (i % 4) * 296, 70 + (i // 4) * 225, w=260, h=195, display={"width": m.get("displayWidth", 3200), "height": m.get("displayHeight", 2400), "aspectRatio": round(m.get("displayWidth", 3200) / m.get("displayHeight", 2400), 6)}, size=m.get("size", 0)))
    # extra fixtures in scenario G/E used? For E we add text filler rows far below to allow pan; they do not affect initial grid.
    for j in range(12):
        cards.append(text_card("txt-%02d" % (j+1), 90 + (j % 4) * 296, 600 + (j // 4) * 140, j))
    return cards

def target_board_id(backend):
    """Frontend opens the board bound to the current topic (tb_...), not necessarily board_default."""
    try:
        boards = backend.req("/api/interactive/boards").get("boards") or []
        for b in boards:
            bid = str(b.get("id") or "")
            if bid.startswith("tb_"):
                return bid
        if boards: return str(boards[0].get("id") or "board_default")
    except Exception:
        pass
    return "board_default"

def write_state(backend, board_id, cards, view=None, note=""):
    seq = int((backend.req("/api/interactive/boards/%s/state" % board_id).get("state") or {}).get("seq") or 0)
    payload = board_state_payload(board_id, seq, cards)
    if view: payload["view"] = view
    res = backend.req("/api/interactive/boards/%s/state" % board_id, {"state": payload, "reason": "phase4a2-probe:" + note}, method="PUT")
    return res

class BrowserSession:
    def __init__(self, pw, dist: Path, url: str, token: str, backend_port: int, out: Path, version: str):
        self.version = version; self.out = out; self.url = url
        self.browser = pw.chromium.launch(executable_path=rt.EDGE, headless=True, args=["--disable-dev-shm-usage", "--no-first-run", "--disable-background-timer-throttling", "--disable-renderer-backgrounding"])
        self.context = self.browser.new_context(viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]}, device_scale_factor=DPR, service_workers="block")
        self.page = self.context.new_page()
        self.page_errors = []; self.console = []
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)[:400]))
        self.page.on("console", lambda m: self.console.append(m.text[:300]) if m.type == "error" else None)
        self.network = rt.attach_network_observer(self.page, backend_port)
        obs = inst.OBSERVER_INIT_JS_TEMPLATE.replace("__BACKEND_PORT__", str(backend_port)).replace("__TOKEN__", token)
        self.page.add_init_script(obs)
        self.cdp = self.context.new_cdp_session(self.page)
        self.cdp.send("Performance.enable")
    def enter(self):
        p = self.page; t_nav = time.time()
        p.goto("about:blank", wait_until="load", timeout=15000)
        p.goto(self.url + "/#/", wait_until="load", timeout=30000)
        p.wait_for_function("()=>{const e=document.querySelector('[data-target-mode=\"interactive\"]'); return !!(e && e.getBoundingClientRect().width>0);}", timeout=30000)
        t_click = time.time()
        pt = p.evaluate("()=>{const e=document.querySelector('[data-target-mode=\"interactive\"]'); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
        p.mouse.move(pt["x"], pt["y"]); p.wait_for_timeout(30); p.mouse.click(pt["x"], pt["y"])
        p.wait_for_function("()=>!!document.querySelector('.board-viewport .board-surface')", timeout=30000)
        t_board = time.time()
        return {"t_nav": t_nav, "t_click": t_click, "t_board": t_board, "clickPoint": pt}
    def close(self):
        try: self.context.close()
        except Exception: pass
        try: self.browser.close()
        except Exception: pass
    def surface_view(self):
        return self.page.evaluate("""()=>{const vp=document.querySelector('.board-viewport'),s=document.querySelector('.board-surface'); if(!vp||!s)return null; const r=vp.getBoundingClientRect(),tr=getComputedStyle(s).transform; let tx=0,ty=0,scale=1; if(tr&&tr!=='none'){const m=tr.match(/matrix[(]([^)]+)[)]/); if(m){const a=m[1].split(',').map(Number); tx=a[4];ty=a[5];scale=a[0];}} return {left:r.left,top:r.top,width:r.width,height:r.height,tx,ty,scale};}""")
    def img_info(self, ids=None):
        return self.page.evaluate("""(ids)=>{const out=[]; for(const e of document.querySelectorAll('[data-im=\"card\"][data-card-id]')){const id=e.getAttribute('data-card-id'); if(ids&&ids.indexOf(id)<0)continue; const img=e.querySelector('img[data-im=\"card-cover-img\"]'); out.push({id, hasCover:!!img, complete: img?!!img.complete:false, naturalWidth: img?img.naturalWidth:0, naturalHeight: img?img.naturalHeight:0, src:(img?(img.currentSrc||img.src||''):'').slice(0,80), state:e.getAttribute('data-card-state')||''});} return out;}""", ids)
    def wait_images_ready(self, ids, timeout_ms=25000):
        t0 = time.time(); deadline = t0 + timeout_ms/1000.0
        while time.time() < deadline:
            info = self.img_info(ids)
            by = {x["id"]: x for x in info}
            if all(by.get(i, {}).get("hasCover") and by.get(i, {}).get("complete") and by[i].get("naturalWidth",0) > 0 for i in ids):
                self.page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                return {"ok": True, "ms": round((time.time()-t0)*1000,2), "images": info}
            time.sleep(0.02)
        return {"ok": False, "ms": round((time.time()-t0)*1000,2), "images": self.img_info(ids)}
    def snap(self):
        try: return self.page.evaluate("()=>window.__p42? window.__p42.snapshot(): null")
        except Exception as ex: return {"error": str(ex)[:160]}
    def heap(self):
        try: return self.cdp.send("Runtime.getHeapUsage")
        except Exception: return {}
    def dom(self):
        try: return self.cdp.send("Memory.getDOMCounters")
        except Exception: return {}

def wait_frames(page, n=2):
    page.evaluate("(n)=>new Promise(r=>{let i=0; const t=()=>{if(++i>=n)r(); else requestAnimationFrame(t);}; requestAnimationFrame(t);})", n)

def snap_mem(browser, backend):
    return {"heap": browser.heap(), "dom": browser.dom(), "backend": backend.process_rss(), "p42": browser.snap()}

def read_hook(backend, out, before=None):
    after = rt.read_hook_stats(out, backend.role)
    return after

def delta_hook(before, after, t_start, t_end):
    try: return rt.hook_delta(before, after, t_start, t_end)
    except Exception as ex: return {"available": False, "error": str(ex)[:300]}

def sample_open(browser, backend, board_id, up, scenario, *, warmup, round_no, order_index, clear_cache=False):
    cards = build_cards(up, scenario)
    expected = ["a-%d" % (i+1) for i in range(8)] if scenario in ("A-empty","A-ready") else ["img-%d" % (i+1) for i in range(8)]
    s = {"orderIndex": order_index, "scenario": scenario, "version": browser.version, "warmup": warmup, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    try:
        # reset state + (if needed) derived cache before timed navigation
        write_state(backend, board_id, cards, note=scenario)
        if clear_cache:
            # Leave the previous document first so its SSE/EventSource and autosave timers cannot race the backend restart.
            try:
                browser.page.goto("about:blank", wait_until="load", timeout=15000)
            except Exception:
                pass
            time.sleep(0.25)
            cdir = backend.cache_dir()
            if cdir.exists(): shutil.rmtree(cdir, ignore_errors=True)
            backend.restart()
            # cache upload map keyed by role already stored in backend.attach_map; restart clears in-process cache only
            time.sleep(0.4)
        before = read_hook(backend, OUT)
        t_start = time.time()
        r = browser.enter()
        # The board id may be resolved by topic-board binding during first load; re-write is not allowed inside the timed sample.
        # target_board_id already points at the tb_ board bound to the current default topic, so cards are present on first load.
        wr = browser.wait_images_ready(expected)
        t_ready = time.time()
        wait_frames(browser.page, 2)
        after = read_hook(backend, OUT)
        evs = rt.events_since(browser.network, r["t_nav"])
        net = rt.summarize_events(evs)
        s["steps"] = {"initial": {"openToReadyMs": round((t_ready - r["t_click"])*1000,2), "totalFromClickMs": round((t_ready - r["t_click"])*1000,2), "imagesOk": wr["ok"], "images": wr["images"], "network": net, "hook": delta_hook(before, after, t_start, t_ready+0.2)}}
        s["timings"] = {"openToReadyMs": round((t_ready - r["t_click"])*1000,2), "allVisibleImagesReadyMs": round((t_ready - r["t_click"])*1000,2)}
        s["network"] = net
        s["memory"] = snap_mem(browser, backend)
        s["p42"] = browser.snap()
        # validity
        if not wr["ok"]: s["invalidReasons"].append("images-not-ready")
        if net.get("failedRequests"):
            # B probe: B has no image-preview endpoint; its preview calls would be 404 only if requested (B frontend never requests it)
            s["invalidReasons"].append("failed-requests-%d" % net["failedRequests"])
        if net.get("boardWrites"):
            s["invalidReasons"].append("board-writes-%d" % net["boardWrites"])
        # verify visual cover natural dimensions and preview usage
        s["evidence"] = {"expected": expected, "coverImages": wr["images"], "p42": browser.snap()}
        s["valid"] = not s["invalidReasons"]
    except Exception as ex:
        s["errors"].append(str(ex)[:500]); s["traceback"] = traceback.format_exc()[-1800:]
    s["finishedAt"] = now_iso(); return s

def zoom_to(browser, target_scale, max_steps=30, delta_per=120.0):
    page = browser.page
    sv = browser.surface_view(); anchor = {"x": sv["left"]+sv["width"]*0.5, "y": sv["top"]+sv["height"]*0.5}
    page.mouse.move(anchor["x"], anchor["y"])
    for k in range(max_steps):
        cur = (browser.surface_view() or {}).get("scale", 1.0)
        if abs(cur - target_scale)/target_scale <= (0.035 if target_scale < 0.5 else 0.012): return cur, k
        delta = -math.log(target_scale/cur)/0.0015
        chunk = max(-360.0, min(360.0, delta))
        if abs(delta) < 1.0: break
        page.mouse.wheel(0, chunk); page.wait_for_timeout(35)
    return (browser.surface_view() or {}).get("scale"), max_steps

def wait_lite_painted(browser, ids, timeout_s=6.0):
    deadline = time.time()+timeout_s
    while time.time() < deadline:
        r = browser.page.evaluate("""()=>{const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); if(!c)return {present:false,painted:0}; return {present:true,painted:Number(c.dataset.liCardCount||0), domCards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length};}""")
        if r.get("present") and r.get("painted",0) >= len(ids) and r.get("domCards",1) == 0: return r
        time.sleep(0.05)
    return browser.page.evaluate("""()=>{const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); return c?{present:true,painted:Number(c.dataset.liCardCount||0),domCards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length}:{present:false,painted:0,domCards:document.querySelectorAll('[data-im=\"card\"][data-card-id]').length};}""")

def sample_E(browser, backend, board_id, up, *, warmup, round_no, order_index):
    scenario = "E"
    cards = build_cards(up, "B")
    expected = ["img-%d" % (i+1) for i in range(8)]
    s = {"orderIndex": order_index, "scenario": scenario, "version": browser.version, "warmup": warmup, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    try:
        write_state(backend, board_id, cards, note="E")
        before = read_hook(backend, OUT); t_start = time.time()
        r = browser.enter(); wr = browser.wait_images_ready(expected); t_ready = time.time()
        initial_net = rt.summarize_events(rt.events_since(browser.network, r["t_nav"]))
        s["steps"] = {"initial": {"openToReadyMs": round((t_ready-r["t_click"])*1000,2), "imagesOk": wr["ok"], "network": initial_net}}
        # E two round trips: 100 -> ~29% -> 100% twice
        for rnd in (1,2):
            t_out = time.time(); sc_out, k_out = zoom_to(browser, 0.29); lite = wait_lite_painted(browser, expected); t_lite = time.time()
            wait_frames(browser.page, 2)
            out_net = rt.summarize_events(rt.events_since(browser.network, t_out))
            out_snap = browser.snap()
            t_in = time.time(); sc_in, k_in = zoom_to(browser, 1.0); wr2 = browser.wait_images_ready(expected); t_in_ready = time.time()
            wait_frames(browser.page, 2)
            in_net = rt.summarize_events(rt.events_since(browser.network, t_in))
            in_snap = browser.snap()
            s["steps"]["zoomOut%d" % rnd] = {"wheelSteps": k_out, "scale": sc_out, "lite": lite, "liteReadyMs": round((t_lite-t_out)*1000,2), "network": out_net, "p42": out_snap}
            s["steps"]["zoomIn%d" % rnd] = {"wheelSteps": k_in, "scale": sc_in, "imagesOk": wr2["ok"], "images": wr2["images"], "returnReadyMs": round((t_in_ready-t_in)*1000,2), "network": in_net, "p42": in_snap}
        t_end = time.time(); after = read_hook(backend, OUT)
        total = rt.summarize_events(rt.events_since(browser.network, r["t_nav"]))
        s["network"] = total; s["hook"] = delta_hook(before, after, t_start, t_end+0.2)
        s["timings"] = {"openToReadyMs": round((t_ready-r["t_click"])*1000,2), "zoomOut1LiteReadyMs": s["steps"]["zoomOut1"]["liteReadyMs"], "zoomIn1ImagesReadyMs": s["steps"]["zoomIn1"]["returnReadyMs"], "zoomOut2LiteReadyMs": s["steps"]["zoomOut2"]["liteReadyMs"], "zoomIn2ImagesReadyMs": s["steps"]["zoomIn2"]["returnReadyMs"], "zoomReturnReadyMs": s["steps"]["zoomIn2"]["returnReadyMs"]}
        s["memory"] = snap_mem(browser, backend)
        s["evidence"] = {"scales": {k: s["steps"][k].get("scale") for k in ("zoomOut1","zoomIn1","zoomOut2","zoomIn2")}, "litePainted": [s["steps"]["zoomOut1"]["lite"].get("painted"), s["steps"]["zoomOut2"]["lite"].get("painted")]}
        if not wr["ok"]: s["invalidReasons"].append("initial-images-not-ready")
        for rnd in (1,2):
            if (s["steps"]["zoomOut%d"%rnd]["scale"] or 1) > 0.45: s["invalidReasons"].append("zoom-out-not-lite-%s" % s["steps"]["zoomOut%d"%rnd]["scale"])
            if (s["steps"]["zoomOut%d"%rnd]["lite"].get("painted",0)) < 8: s["invalidReasons"].append("lite-not-painted-%s" % s["steps"]["zoomOut%d"%rnd]["lite"].get("painted"))
            if not s["steps"]["zoomIn%d"%rnd]["imagesOk"]: s["invalidReasons"].append("zoom-in-images-not-ready")
        s["valid"] = not s["invalidReasons"]
    except Exception as ex:
        s["errors"].append(str(ex)[:500]); s["traceback"] = traceback.format_exc()[-1800:]
    s["finishedAt"] = now_iso(); return s

def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--scenarios", default="A-empty,A-ready,B,C,E")
    ap.add_argument("--versions", default="B,T")
    ap.add_argument("--formal", action="store_true")
    ap.add_argument("--no-warm", action="store_true")
    ap.add_argument("--dist-B", default=r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4")
    ap.add_argument("--dist-T", default=r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-f9bccfb4")
    ap.add_argument("--backend-B", default=r"D:\qio-dev\worktrees\qio-p4a1-lead\backend\src")
    ap.add_argument("--backend-T", default=r"D:\qio-dev\worktrees\qio-p4a2-lead\backend\src")
    a = ap.parse_args(); OUT = Path(a.out).resolve(); OUT.mkdir(parents=True, exist_ok=True)
    scenarios = [x.strip() for x in a.scenarios.split(",") if x.strip()]
    # fixture dir under out (not committed)
    fx_dir = OUT / "fixtures"
    manifest = rt.ensure_fixtures(fx_dir, PIL_PY)
    hook_dir = OUT / "hook-inject"; hook_dir.mkdir(parents=True, exist_ok=True)
    (hook_dir / "sitecustomize.py").write_text(inst.HOOK_SITECUSTOMIZE_SRC, encoding="utf-8")
    (OUT / "hook-stats").mkdir(exist_ok=True)
    fake = rt.start_fake_provider()
    allowed = "http://127.0.0.1,http://localhost,http://tauri.localhost"
    # isolated backends + static servers
    envs = {}
    for role, distdir, src in (("B", a.dist_B, a.backend_B), ("T", a.dist_T, a.backend_T)):
        if role not in a.versions.split(","): continue
        static = rt.StaticServer(Path(distdir))
        backend = rt.ProbeBackend(role, src=Path(src), python=sys.executable, data_dir=OUT / ("backend-data-" + role), out=OUT, hook_dir=(hook_dir if role == "T" else None), allowed_origins=allowed)
        # Note: hook module functions gracefully no-op for B where new modules absent
        backend.start(); backend.seed(fake.server_port)
        try:
            ups = rt.upload_fixtures(backend, fx_dir, manifest, OUT)
            backend.attach_map = ups["created"]
            # verify map key format
        except Exception:
            # upload_fixtures uses backend.attach_map only in warm_previews; build map from uploads file
            data = json.loads((OUT / ("uploads-%s.json" % role)).read_text(encoding="utf-8"))
            backend.attach_map = data["created"]
        envs[role] = {"static": static, "backend": backend, "dist": str(distdir), "src": str(src), "identity": rt.serve_identity(Path(distdir))}
        print("[setup]", role, envs[role]["identity"], flush=True)
    with sync_playwright() as pw:
        browsers = {}
        for role in envs:
            env = envs[role]
            browsers[role] = BrowserSession(pw, Path(env["dist"]), env["static"].url, env["backend"].token, env["backend"].port, OUT, role)
        for role, browser in browsers.items():
            backend = envs[role]["backend"]
            try:
                browser.enter(); time.sleep(0.8)
                backend.board_id = target_board_id(backend)
                print("[preopen]", role, "board=", backend.board_id, flush=True)
            except Exception as ex:
                backend.board_id = "board_default"; print("[preopen-err]", role, ex, flush=True)
        raw = {"generatedAt": now_iso(), "mode": "formal" if a.formal else "smoke", "samples": [], "environment": {"viewport": list(VIEWPORT), "dpr": DPR, "edge": rt.EDGE, "python": sys.version, "scenarios": scenarios, "fixtureGenerator": manifest.get("generator"), "fixtures": [{"key": it["key"], "file": it["file"], "width": it.get("displayWidth"), "height": it.get("displayHeight"), "bytes": it.get("bytes"), "sha256": it.get("sha256")} for it in manifest.get("items", [])]}, "versions": {r: {"dist": envs[r]["dist"], "identity": envs[r]["identity"], "backendSrc": envs[r]["src"]} for r in envs}}
        try:
            for sc in scenarios:
                role_list = [r for r in ("B","T") if r in envs]
                if not a.formal:
                    for role in role_list:
                        env = envs[role]; backend = env["backend"]; browser = browsers[role]
                        # warm T previews for A-ready/E if requested
                        s = sample_open(browser, backend, target_board_id(backend), backend.attach_map, sc, warmup=True, round_no=0, order_index=0, clear_cache=(sc in ("A-empty","B") and role=="T")) if sc in ("A-empty","A-ready","B","C") else sample_E(browser, backend, target_board_id(backend), backend.attach_map, warmup=True, round_no=0, order_index=0)
                        raw["samples"].append(s); print("[smoke]", sc, role, "valid=", s.get("valid"), s.get("errors", [])[:1], flush=True)
                else:
                    # formal: B warm, T warm, B1, T1, T2, B2, B3, T3
                    plan = [("B", True, 0), ("T", True, 0), ("B", False, 1), ("T", False, 1), ("T", False, 2), ("B", False, 2), ("B", False, 3), ("T", False, 3)]
                    order = 0
                    for role, warm, rnd in plan:
                        env = envs[role]; backend = env["backend"]; browser = browsers[role]; order += 1
                        # Existing-preview scenarios: T must have the needed preview tiers fully generated before the timed sample.
                        # B has no preview endpoint; its baseline is always the original content path.
                        if role == "T":
                            if sc in ("A-ready",):
                                rt.warm_previews(backend, [(backend.attach_map["img01"]["attachmentId"],512)], out=OUT, label="%s-%s-%s" % (sc, role, "warm" if warm else "r%d" % rnd))
                            elif sc == "C":
                                rt.warm_previews(backend, [(backend.attach_map[k]["attachmentId"],512) for k in ("img01","img02","img03","img04","img05","img06","img07","img08")], out=OUT, label="%s-%s-%s" % (sc, role, "warm" if warm else "r%d" % rnd))
                            elif sc == "E":
                                rt.warm_previews(backend, [(backend.attach_map[k]["attachmentId"],512) for k in ("img01","img02","img03","img04","img05","img06","img07","img08")] + [(backend.attach_map[k]["attachmentId"],256) for k in ("img01","img02","img03","img04","img05","img06","img07","img08")] + [(backend.attach_map[k]["attachmentId"],128) for k in ("img01","img02","img03","img04","img05","img06","img07","img08")], out=OUT, label="%s-%s-%s" % (sc, role, "warm" if warm else "r%d" % rnd))
                        if sc in ("A-empty","A-ready","B","C"):
                            s = sample_open(browser, backend, target_board_id(backend), backend.attach_map, sc, warmup=warm, round_no=0 if warm else rnd, order_index=order, clear_cache=(sc in ("A-empty","B") and role=="T"))
                        else:
                            s = sample_E(browser, backend, target_board_id(backend), backend.attach_map, warmup=warm, round_no=0 if warm else rnd, order_index=order)
                        raw["samples"].append(s); print("[sample]", sc, role, "warmup" if warm else ("r%d" % rnd), "valid=", s.get("valid"), "reasons=", s.get("invalidReasons", []), "err=", s.get("errors", [])[:1], flush=True)
                        rt.write_json(OUT / "raw.json", raw)
        finally:
            for b in browsers.values():
                try: b.close()
                except Exception: pass
    for env in envs.values():
        try: env["static"].stop()
        except Exception: pass
        try: env["backend"].stop()
        except Exception: pass
    try: fake.shutdown(); fake.server_close()
    except Exception: pass
    rt.write_json(OUT / "raw.json", raw)
    print("[done]", OUT / "raw.json", flush=True)

if __name__ == "__main__":
    main()