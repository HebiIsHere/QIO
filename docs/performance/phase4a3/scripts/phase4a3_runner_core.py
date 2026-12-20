# -*- coding: utf-8 -*-
"""QIO Phase 4A3 Lead formal measurement runner (test tooling only; no production edits).
Scale: S0 x2, S1 x3, S2 x3, S3 x2, S4 x1 group = 3 same-document enter/exit cycles.
One formal sample at a time: one isolated backend, one Playwright browser, one page.
"""
from __future__ import annotations
import argparse, json, os, shutil, statistics, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a3_harness as h
import phase4a3_layouts as L
import phase4a3_actions as A
from playwright.sync_api import sync_playwright
import resource_monitor as rm
import resource_guard as rg

A1_SHA = "5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f"
DIST_DEFAULT = r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4"
SRC_DEFAULT = r"D:\qio-dev\worktrees\qio-p4a3-lead\backend\src"
RUN_DEFAULT = r"D:\qio-dev\_work\qio-phase4a3-run"
RESULT_DEFAULT = str(HERE.parent / "data")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
VIEWPORT = (1656, 1026); DPR = 1
CLICK_SEL = '#composer-mode-switch button.mode-btn[data-target-mode="interactive"]'
CONV_SEL = '#composer-mode-switch button.mode-btn[data-target-mode="conversation"]'


def log(*a):
    print(*a, flush=True)


def epoch_of(page, perfms):
    try:
        origin = float(page.evaluate("() => performance.timeOrigin"))
        return origin + float(perfms) / 1000.0
    except Exception:
        return None


class ScenarioEnv:
    def __init__(self, sc, dist, src, run_dir, result_dir, python):
        self.sc = sc; self.dist = Path(dist); self.src = Path(src); self.run_dir = Path(run_dir); self.result_dir = Path(result_dir)
        self.python = python
        self.data_dir = self.run_dir / "data" / ("S2" if sc == "S4" else sc)
        self.be = None; self.fake = None; self.static = None
        self.uploads = None; self.topic = None; self.board = None; self.layout = None
        self.scenario_dir = self.result_dir / sc
        self.scenario_dir.mkdir(parents=True, exist_ok=True)

    def prepare(self, reset=True):
        if reset and self.data_dir.exists():
            # only remove the exact temp data dir under our external run dir
            resolved = self.data_dir.resolve(); base = (self.run_dir / "data").resolve()
            if base not in resolved.parents: raise RuntimeError("refuse removing non-owned data dir")
            shutil.rmtree(resolved)
        manifest = json.loads((self.run_dir / "fixtures" / "fixtures-manifest.json").read_text(encoding="utf-8"))
        self.fake = h.start_fake_provider()
        self.static = h.StaticServer(self.dist)
        self.be = h.ProbeBackend(src=self.src, python=self.python, data_dir=self.data_dir, out_dir=self.scenario_dir / "backend-logs", port=8734)
        self.be.start()
        seed = self.be.seed(self.fake.server_port)
        self.topic = self.be.current_topic()
        self.board, bound = self.be.bind_topic_board(self.topic)
        if self.sc == "S0":
            self.uploads = {}
        else:
            if self.sc in ("S2", "S4"):
                # S4 reuses S2 data dir; if uploads cache present use it; for S2 formal seed we uploaded fresh
                pass
            self.uploads = self.be.upload_all(manifest, self.run_dir / "fixtures", out_path=self.scenario_dir / "uploads-progress.json")
        self.manifest = manifest
        self.layout = L.layout(self.sc, self.uploads)
        cards = self.layout["cards"]
        # S4 reuses the S2 seeded state as-is: verify identical rather than re-write seq.
        if self.sc == "S4":
            st = self.be.get_state(self.board)
            existing = (st.get("state") or {}).get("cards") or []
            if [c.get("id") for c in existing] != [c.get("id") for c in cards]:
                self.be.put_state(self.board, cards, self.topic, "phase4a3 S4 reuse S2 layout")
        else:
            self.be.put_state(self.board, cards, self.topic, "phase4a3 " + self.sc + " synthetic layout")
        state = self.be.get_state(self.board)
        written_ids = [c.get("id") for c in (state.get("state") or {}).get("cards") or []]
        if written_ids != [c.get("id") for c in cards]:
            raise RuntimeError("board state readback mismatch: expected %d got %d" % (len(cards), len(written_ids)))
        self.seed_doc = {"scenario": self.sc, "topicId": self.topic, "boardId": self.board, "seed": seed, "bound": bound,
                         "dataDirHash": __import__("hashlib").sha256(str(self.data_dir.resolve()).encode()).hexdigest()[:10],
                         "stateReadback": h.board_cards_count(state), "expectedVisibleImages": self.layout["expectedVisibleImages"],
                         "expectedVisibleImageAttachments": self.layout["expectedVisibleImageAttachments"],
                         "layoutDescription": self.layout.get("description"), "layoutCounts": self.layout.get("counts"),
                         "uploadedDistinct": len(self.uploads), "uploadedAttachments": {k: v["attachmentId"] for k, v in self.uploads.items()},
                         "visibleCardsAtIdentity": self.expected_visible_cards()}
        h.write_json(self.scenario_dir / "seed.json", self.seed_doc)
        log("[seed]", self.sc, "topic", self.topic, "board", self.board, "cards", self.seed_doc["stateReadback"], "attachments", len(self.uploads))

    def expected_visible_cards(self):
        # geometry at identity: world x in [0,1600), y in [0,900) (fully/intersecting); using <=335 cols etc: check any overlap area
        out = []
        for c in self.layout["cards"]:
            x, y, w, hh = c["x"], c["y"], c["w"], c["h"]
            if x + w > 0 and x < 1600 and y + hh > 0 and y < 900:
                out.append(c["id"])
        return out

    def stop(self):
        try: self.be.stop()
        except Exception: log("backend.stop error", traceback.format_exc()[-300:])
        try: self.static.stop()
        except Exception: pass
        try: self.fake.shutdown(); self.fake.server_close()
        except Exception: pass


def new_page(pw, env, page_out, mode="formal"):
    br = pw.chromium.launch(executable_path=CHROME, headless=True, args=["--no-first-run", "--disable-dev-shm-usage", "--enable-precise-memory-info"])
    ctx = br.new_context(viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]}, device_scale_factor=DPR, service_workers="block", accept_downloads=False)
    ctx.set_default_timeout(30000)
    page = ctx.new_page(); errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:500]))
    page.add_init_script(A.VIEW_SEED_JS)
    sd = HERE
    page.add_init_script((sd / "opening_probe.js").read_text(encoding="utf-8"))
    page.add_init_script((sd / "interaction_probe.js").read_text(encoding="utf-8"))
    page.add_init_script((sd / "resource_probe.js").read_text(encoding="utf-8"))
    return br, ctx, page, errs


def goto_conversation(page, env, timeout=45000):
    nav_wall = time.time()
    page.goto(env.static.url + "/#/", wait_until="load", timeout=timeout)
    page.wait_for_function("""() => { const e=document.querySelector('#composer-mode-switch button.mode-btn[data-target-mode=\"interactive\"]'); if(!e) return false; const r=e.getBoundingClientRect(); return r.width>0 && r.height>0 && getComputedStyle(e).visibility!=='hidden'; }""", timeout=timeout)
    switch_ms = (time.time() - nav_wall) * 1000
    page.wait_for_timeout(250)
    return {"navigationWall": nav_wall, "switchVisibleMs": round(switch_ms, 1)}


def click_mode(page, sel):
    pt = page.evaluate("""(sel) => { const e=document.querySelector(sel); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2, y:r.y+r.height/2, w:r.width, h:r.height}; }""", sel)
    if not pt: raise RuntimeError("mode button not found: " + sel)
    page.mouse.move(pt["x"], pt["y"]); page.wait_for_timeout(30)
    t = time.time(); page.mouse.click(pt["x"], pt["y"]); return pt, t


def wait_open_phase(page, timeout_s=40.0):
    """Poll only tiny scalars; does not read heavy frames."""
    t0 = time.time(); phase = None
    while time.time() - t0 < timeout_s:
        st = page.evaluate("() => { const O=window.__A3_OPENING; return O? {phase:O.phase, marks:O.marks.map(m=>m.name)} : null; }")
        phase = (st or {}).get("phase")
        if st and all(x in st["marks"] for x in ("T8", "T9")) and phase in ("settled", "timeout", "stopped"):
            break
        if st and phase in ("settled", "timeout") and "T9" in st["marks"]:
            break
        if st and "T4" in st["marks"] and "T9" not in st["marks"]:
            # still wait until maxDuration or settled (e.g. S0 will timeout)
            pass
        if phase in ("settled", "timeout") and time.time() - t0 > 0.5 and st and ("T9" in st["marks"] or phase == "timeout"):
            break
        page.wait_for_timeout(100)
    return phase


def reset_and_configure_opening(page, env, target_attachments):
    guard = getattr(page, '_guard', None)
    if guard is not None: guard.check_during_round()
    page.evaluate("() => window.__A3_OPENING.reset({config:true})")
    cfg = {"boardId": env.board, "topicId": env.topic, "autoTargets": True, "autoResetOnEntry": True, "stableFrames": 3, "idleMs": 300, "heartbeatMs": 250, "maxDurationMs": 30000 if env.sc != "S0" else 7000}
    if target_attachments:
        cfg["targetAttachmentIds"] = target_attachments
    r = page.evaluate("(patch) => window.__A3_OPENING.configure(patch)", cfg)
    if not r or not r.get("ok"): raise RuntimeError("opening configure failed: %s" % r)


def res_snapshot(page):
    try:
        return page.evaluate("() => window.__A3_RESOURCES ? window.__A3_RESOURCES.snapshot() : null")
    except Exception as ex:
        return {"error": str(ex)[:200]}


def dom_node_snapshot(page, tag, extra=None):
    try:
        m = page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const sf=document.querySelector('.board-surface'); const stg=document.querySelector('[data-im="interactive-stage"]'); let tx=0,ty=0,scale=1; if(sf){const tr=getComputedStyle(sf).transform; if(tr&&tr!=='none'){const m=tr.match(/matrix[(]([^)]+)[)]/); if(m){const a=m[1].split(',').map(Number); tx=a[4];ty=a[5];scale=a[0];}}} const pm=window.performance&&performance.memory?{usedJSHeapSize:performance.memory.usedJSHeapSize,totalJSHeapSize:performance.memory.totalJSHeapSize,jsHeapSizeLimit:performance.memory.jsHeapSizeLimit}:null; const lc=document.querySelector('canvas[data-im="board-lite-canvas"]'); const cards=[...document.querySelectorAll('article[data-im="card"][data-card-id]')]; const covers=[...document.querySelectorAll('img[data-im="card-cover-img"]')]; return {t:performance.now(), view:{tx,ty,scale}, board:stg?stg.getAttribute('data-board-id'):null, topic:stg?stg.getAttribute('data-topic-id'):null, phase:stg?stg.getAttribute('data-switch-phase'):null, inert:stg?Boolean(stg.inert||stg.hasAttribute('inert')):null, boardSurface:!!sf, domCards:cards.length, domNodes:document.getElementsByTagName('*').length, imgCovers:covers.length, imgReady:covers.filter(i=>i.complete&&i.naturalWidth>0&&i.naturalHeight>0).length, imgLoadError:covers.filter(i=>i.complete&&i.naturalWidth===0).length, lite: lc? {width:lc.width,height:lc.height,liCardCount:Number(lc.dataset.liCardCount||0)}:null, pageMemory:pm, selected:[...document.querySelectorAll('article[data-im=\"card\"].selected')].map(e=>e.getAttribute('data-card-id'))}; }""")
    except Exception as ex:
        m = {"error": str(ex)[:200]}
    rec = {"tag": tag, "wall": time.time(), **(m or {})}
    if extra: rec.update(extra)
    return rec


def resource_snapshot(page, tag, wall=None):
    s = res_snapshot(page)
    return {"tag": tag, "wall": wall or time.time(), "t": time.time(), "snapshot": s}


def pan_to_ty(page, target_ty, max_drags=30, tol=4.0, duration_ms=180.0):
    """Real blank pointer drags to converge view.y to target (same coordinate as CSS transform ty). Verifies actual position."""
    steps = []; drags = 0
    for n in range(max_drags):
        sv = A.read_state_view(page)
        cur = sv["ty"]; delta = target_ty - cur
        if abs(delta) <= tol: break
        dy = max(-420.0, min(420.0, delta))
        # pick blank point: for upward content motion (dy<0) start near bottom; otherwise near top
        fy = 0.93 if dy < 0 else 0.07
        pt = page.evaluate("""(fy) => { const vp=document.querySelector('.board-viewport'); if(!vp) return null; const r=vp.getBoundingClientRect(); const xs=[0.1,0.15,0.2,0.28,0.35,0.42,0.5,0.58,0.65,0.72,0.8,0.9,0.95,0.05,0.02]; const ys=[]; for(let d=0; d<=6; d++){ ys.push(fy-d*0.07, fy+d*0.07); } for(const yf of ys){ for(const xf of xs){ const x=Math.round(r.left+r.width*xf), y=Math.round(r.top+r.height*yf); if(y<r.top+2||y>r.bottom-2) continue; const e=document.elementFromPoint(x,y); if(e && !e.closest('article[data-im="card"]') && !e.closest('button') && !e.closest('input') && !e.closest('[contenteditable]') && !e.closest('canvas[data-im="board-lite-canvas"]') && e.closest('.board-viewport')) return {x,y}; } } return null; }""", fy)
        if not pt: raise RuntimeError("no blank pan point target_ty=%s sv=%s" % (target_ty, sv))
        x = pt["x"]; y = pt["y"]
        y2 = min(sv["top"] + sv["height"] - 3, max(sv["top"] + 3, y + dy))
        t0 = time.perf_counter()
        page.mouse.move(x, y); page.wait_for_timeout(20); page.mouse.down()
        try:
            for k in range(1, 7):
                page.mouse.move(x, y + (y2 - y) * k / 6)
                page.wait_for_timeout(18)
            page.wait_for_timeout(20)
        finally:
            page.mouse.up()
        page.wait_for_timeout(90)
        after = A.read_state_view(page)
        steps.append({"from": [x, y], "to": [x, y2], "tyBefore": round(sv["ty"], 2), "tyAfter": round(after["ty"], 2), "wallMs": round((time.perf_counter() - t0) * 1000, 1)})
        drags += 1
    final = A.read_state_view(page)
    return {"targetTy": target_ty, "ty": round(final["ty"], 2), "tx": round(final["tx"], 2), "scale": final["scale"], "drags": drags, "steps": steps, "ok": abs(final["ty"] - target_ty) <= tol}


def visible_ready_ids(page, prefix="", img_only=True, min_area_frac=0.0):
    v = A.view_dom_info(page)
    if not v: return []
    out = []
    for c in v["cards"]:
        if not c.get("mounted", True):
            pass
    return out


def wait_visible_ready(page, ids=None, timeout_ms=25000, guard=None):
    """Wait for DOM ids: same criterion as before; guarded calls poll in short slices."""
    ids = list(ids or [])
    if not ids: return {"ok": True, "empty": True, "firstByCard": {}, "latest": {}}
    guard = guard or getattr(page, "_guard", None)
    if isinstance(page, rg.GuardedPage) and guard is not None:
        # The prior single blocking browser Promise cannot observe Python-side halts.
        # Poll tiny readonly card state at the same ~an rAF cadence; criterion unchanged.
        started = page.evaluate("() => performance.now()")
        deadline = started + float(timeout_ms)
        first = {}; latest = {}; checks = 0
        info_expr = """(ids) => { const vp=document.querySelector('.board-viewport'); const live=vp?vp.getBoundingClientRect():null; const out={}; for(const id of ids){ const e=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(id)+'"]'); if(!e){out[id]={mounted:false,ok:false};continue;} const r=e.getBoundingClientRect(); if(!live){out[id]={mounted:true,ok:false};continue;} const overlap=Math.max(0,Math.min(r.right,live.right)-Math.max(r.left,live.left))*Math.max(0,Math.min(r.bottom,live.bottom)-Math.max(r.top,live.top)); const im=e.querySelector('img[data-im="card-cover-img"]'); let ok=false, kind='text'; if(im){kind='image';const cs=getComputedStyle(im);const ir=im.getBoundingClientRect();ok=im.complete===true&&im.naturalWidth>0&&im.naturalHeight>0&&cs.display!=='none'&&cs.visibility!=='hidden'&&Number(cs.opacity)>0&&ir.width>0&&ir.height>0&&overlap>0;}else{const cs=getComputedStyle(e);ok=cs.display!=='none'&&cs.visibility!=='hidden'&&r.width>0&&r.height>0&&overlap>0;}out[id]={mounted:true,ok,kind,overlap:Math.round(overlap)}; } return {t:performance.now(),cards:out}; }"""
        pending = set(ids)
        while pending:
            guard.check_during_round()
            page.wait_for_timeout(42)
            res = page.evaluate(info_expr, ids)
            now = res["t"]; checks += 1
            for cid in list(pending):
                f = res["cards"][cid]; latest[cid] = f
                if f.get("ok"):
                    if cid not in first: first[cid] = now
                    if now - first[cid] >= 15: pending.discard(cid)
                elif cid in first: del first[cid]
            if not pending:
                return {"ok": True, "started": started, "allComplete": res["t"], "firstByCard": first, "firstValid": min(first.values()), "checks": checks, "latest": latest}
            if now >= deadline:
                return {"ok": False, "started": started, "pending": sorted(pending), "firstByCard": first, "latest": latest, "checks": checks, "elapsedMs": now - started}
        # unreachable
    return page.evaluate("""({ids, timeoutMs}) => new Promise(resolve => {
      const t0=performance.now(), deadline=t0+timeoutMs; const first={}; let pending=new Set(ids); let checks=0; let latest={};
      function info(id){ const e=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(id)+'"]'); if(!e) return {mounted:false, ok:false}; const r=e.getBoundingClientRect(); const v=document.querySelector('.board-viewport').getBoundingClientRect(); const im=e.querySelector('img[data-im="card-cover-img"]'); const overlap=Math.max(0,Math.min(r.right,v.right)-Math.max(r.left,v.left))*Math.max(0,Math.min(r.bottom,v.bottom)-Math.max(r.top,v.top)); let ok=false, kind='text'; if(im){ kind='image'; const cs=getComputedStyle(im); const ir=im.getBoundingClientRect(); ok=im.complete===true&&im.naturalWidth>0&&im.naturalHeight>0&&cs.display!=='none'&&cs.visibility!=='hidden'&&Number(cs.opacity)>0&&ir.width>0&&ir.height>0&&overlap>0; } else { const cs=getComputedStyle(e); ok=cs.display!=='none'&&cs.visibility!=='hidden'&&r.width>0&&r.height>0&&overlap>0; } return {mounted:true, ok, kind, overlap:Math.round(overlap)}; }
      function tick(){ const now=performance.now(); checks++; for(const id of Array.from(pending)){ const f=info(id); latest[id]=f; if(f.ok){ if(first[id]===undefined) first[id]=now; if(now-first[id]>=15) pending.delete(id); } else if(first[id]!==undefined) delete first[id]; } if(!pending.size) return resolve({ok:true, started:t0, allComplete:performance.now(), firstByCard:first, firstValid:Math.min(...Object.values(first)), checks, latest}); if(performance.now()>=deadline) return resolve({ok:false, started:t0, pending:Array.from(pending), firstByCard:first, latest, checks, elapsedMs:performance.now()-t0}); requestAnimationFrame(tick); }
      requestAnimationFrame(tick);
    })""", {"ids": ids, "timeoutMs": timeout_ms})


def visible_image_ids(page):
    v = A.view_dom_info(page)
    if not v: return []
    return [c["id"] for c in v["cards"] if c.get("visible")]


def wait_lite(page, timeout_ms=8000):
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < timeout_ms:
        s = A.lite_snapshot(page)
        # Production keeps at most one full DOM card (the selected/active card) mounted while the Lite layer paints all cards;
        # "Lite state" is therefore: liCardCount > 0 and dom cards <= 1 (0 or 1). Record actual numbers.
        if s.get("present") and s.get("liCardCount", 0) > 0 and s.get("domCards", 0) <= 1:
            return {"ok": True, "waitedMs": round((time.perf_counter() - t0) * 1000, 1), "state": s}
        page.wait_for_timeout(80)
    return {"ok": False, "waitedMs": round((time.perf_counter() - t0) * 1000, 1), "state": A.lite_snapshot(page)}


def wait_normal(page, timeout_ms=8000):
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < timeout_ms:
        s = A.lite_snapshot(page); v = A.read_state_view(page)
        if s.get("present") and s.get("liCardCount", 0) == 0 and s.get("domCards", 0) > 0 and v and abs(v["scale"] - 1.0) < 0.02:
            return {"ok": True, "waitedMs": round((time.perf_counter() - t0) * 1000, 1), "state": s, "view": v}
        page.wait_for_timeout(80)
    return {"ok": False, "waitedMs": round((time.perf_counter() - t0) * 1000, 1), "state": A.lite_snapshot(page), "view": A.read_state_view(page)}


def run_gesture_suite(page, env, out, guard=None):
    """S2/S3 same-page continuous operations with real inputs; returns all probe exports."""
    import math
    guard = guard or getattr(page, "_guard", None)
    rnd = {"segments": [], "steps": {}, "notes": []}
    page.evaluate("() => window.__A3_INTERACTION.reset()")
    page.wait_for_timeout(1100)  # pure idle baseline before any segment
    pre_idle = page.evaluate("() => window.__A3_INTERACTION.getSummary().idle")
    inter = page.evaluate("() => window.__A3_INTERACTION.reset()")
    rnd["probeReset"] = inter
    sc = env.sc
    vp0 = A.view_dom_info(page)
    rnd["initialView"] = {"tx": vp0["tx"], "ty": vp0["ty"], "scale": vp0["scale"], "board": vp0["board"], "topic": vp0["topic"], "domCards": vp0["totalCards"]}

    def seg(label, fn):
        start = page.evaluate("(l) => window.__A3_INTERACTION.startSegment(l)", label)
        try:
            if guard is not None and "drag_card_by_id" in repr(fn.__code__.co_names):
                # Existing drag helpers do not call the guard themselves; use the guarded-compatible callable below.
                res = fn()
            else:
                res = fn()
        except rg.ResourceLimitAbort:
            try:
                page.evaluate("(l) => window.__A3_INTERACTION.endSegment(l)", label)
            except Exception:
                pass
            raise
        except Exception as ex:
            res = {"error": str(ex)[:400]}; traceback.print_exc()
        end = page.evaluate("(l) => window.__A3_INTERACTION.endSegment(l)", label)
        rec = {"label": label, "startReturned": start, "endSummary": end, "action": res}
        rnd["segments"].append(rec)
        log("[segment]", sc, label, json.dumps({"action": {k: v for k, v in res.items() if k not in ("steps",)}, "dur": (end or {}).get("durationMs"), "raf": (end or {}).get("raf")}, ensure_ascii=False)[:900])
        return res, end

    # 1 continuous pan ~4 s: circular real pointer drag on blank region
    def do_pan():
        pt = A.find_blank_point(page, 0.965, 0.5)
        if not pt: raise RuntimeError("no continuous pan point")
        sv0 = A.read_state_view(page)
        t0 = time.perf_counter(); page.mouse.move(pt["x"], pt["y"]); page.wait_for_timeout(20)
        try:
            guard_check = guard.check_during_round() if guard is not None else None
        except Exception:
            return {"cancelledBeforeDown": True}
        page.mouse.down()
        n = 0; views = []
        try:
            while (time.perf_counter() - t0) * 1000 < 4000:
                el = (time.perf_counter() - t0) * 1000
                a = el / 900.0 * 2 * math.pi
                page.mouse.move(pt["x"] + 30 * math.sin(a), pt["y"] + 30 * (1 - math.cos(a)))
                n += 1
                if n in (30, 90): views.append(A.read_state_view(page))
                page.wait_for_timeout(14)
            if guard is not None: guard.check_during_round()
        finally:
            page.mouse.up()
        t1 = time.perf_counter(); page.wait_for_timeout(100)
        sv1 = A.read_state_view(page)
        return {"point": pt, "events": n, "wallMs": round((t1 - t0) * 1000, 2), "viewBefore": sv0, "viewMid": views, "viewAfter": sv1}
    seg("pan", do_pan)

    # 2 drag ordinary text card ~3 s
    text_id = "s2-text-01" if sc == "S2" else "s3-t01"
    def do_drag_text(): return A.drag_card_by_id(page, text_id, duration_ms=3000, guard=guard)
    seg("drag-text", do_drag_text)

    # 3 drag image card ~3 s (S2 only; S3 has no image card)
    if sc == "S2":
        seg("drag-image", lambda: A.drag_card_by_id(page, "s2-img-01", duration_ms=3000, guard=guard))

    # 4 continuous zoom ~4 s: wheel oscillation; scale seen from actual CSS transform
    def do_zoom():
        anchor = (1540.0, 548.0)
        page.mouse.move(anchor[0], anchor[1]); page.wait_for_timeout(30)
        z0 = A.read_state_view(page); t0 = time.perf_counter(); n = 0; seen = []
        while (time.perf_counter() - t0) * 1000 < 4000:
            sign = 1 if (n % 24) < 12 else -1
            page.mouse.wheel(0, sign * 14)
            n += 1
            if n % 24 == 0:
                sv = A.read_state_view(page); seen.append({"step": n, "tMs": round((time.perf_counter() - t0) * 1000, 1), "scale": sv["scale"], "tx": round(sv["tx"], 1), "ty": round(sv["ty"], 1)})
            page.wait_for_timeout(14)
            if guard is not None: guard.check_during_round()
        t1 = time.perf_counter(); page.wait_for_timeout(160); z1 = A.read_state_view(page)
        return {"anchor": anchor, "events": n, "wallMs": round((t1 - t0) * 1000, 2), "scaleBefore": z0["scale"], "scaleAfter": z1["scale"], "scaleSamples": seen, "viewAfter": z1}
    seg("zoom-continuous", do_zoom)
    # untimed restore to exact 100% at same centre anchor before Lite test
    page.mouse.move(1540.0, 548.0); page.wait_for_timeout(30)
    pre_restore = A.read_state_view(page)
    zr = A.zoom_to_scale(page, 1.0) if abs(pre_restore["scale"] - 1.0) > 0.02 else {"target": 1.0, "scale": pre_restore["scale"], "steps": 0}
    page.wait_for_timeout(250)
    post_zr = A.read_state_view(page)
    vis_ids = visible_image_ids(page) if sc == "S2" else [c["id"] for c in A.view_dom_info(page)["cards"] if c["visible"]]
    ready_after_zr = wait_visible_ready(page, vis_ids, 25000)
    rnd["steps"]["afterZoomContinuousRestore"] = {"beforeScale": pre_restore["scale"], "zoom": zr, "view": post_zr, "visibleIds": vis_ids, "ready": {"ok": ready_after_zr.get("ok"), "elapsedMs": round((ready_after_zr.get("allComplete", 0) - ready_after_zr.get("started", 0)), 1) if ready_after_zr.get("ok") else None}}

    # 5 one 100% -> ~29% Lite transition
    page.mouse.move(1540.0, 548.0); page.wait_for_timeout(30)
    v_before = A.read_state_view(page)
    def do_lite():
        t0 = time.perf_counter()
        z = A.zoom_to_scale(page, 0.29)
        tz = time.perf_counter()
        lw = wait_lite(page)
        t1 = time.perf_counter()
        return {"zoom": z, "zoomMs": round((tz - t0) * 1000, 2), "lite": lw, "wallMs": round((t1 - t0) * 1000, 2), "view": A.read_state_view(page), "dom": A.view_dom_info(page)["totalCards"]}
    lite_res, _ = seg("lite-out", do_lite)
    m6 = dom_node_snapshot(page, "M6-lite")
    m6_res = resource_snapshot(page, "M6-lite")
    rnd["steps"]["M6"] = m6
    h.write_json(out / "resource-M6.json", m6_res)

    # 6 restore 29% -> 100% normal display
    def do_restore():
        t0 = time.perf_counter()
        z = A.zoom_to_scale(page, 1.0)
        wn = wait_normal(page)
        t1 = time.perf_counter()
        v = A.read_state_view(page); vd = A.view_dom_info(page)
        vis_imgs = [c["id"] for c in vd["cards"] if c.get("visible")]
        wr = None; t2 = t1
        if sc == "S2":
            wr = wait_visible_ready(page, vis_imgs, 25000)
            t2 = time.perf_counter()
        return {"zoom": z, "waitNormal": wn, "toNormalMs": round((t1 - t0) * 1000, 2), "view": v, "visibleCards": len(vis_imgs), "domCards": vd["totalCards"], "visibleImgReady": (wr if wr and "latest" not in wr else None), "imagesReady": bool(wr.get("ok")) if wr else None, "firstValidMs": round((wr.get("firstValid") or 0) - (wr.get("started") or 0), 1) if wr and wr.get("ok") else None, "imagesReadyElapsedMs": round((t2 - t0) * 1000, 2), "wallMs": round((t2 - t0) * 1000, 2)}
    restore_res, _ = seg("restore-normal", do_restore)
    m7 = dom_node_snapshot(page, "M7-restored"); m7_res = resource_snapshot(page, "M7-restored")
    rnd["steps"]["M7"] = m7; h.write_json(out / "resource-M7.json", m7_res)

    # 7 post-stop recovery ~2.6 s rAF segment (no input)
    def do_recovery():
        t0 = time.perf_counter(); page.wait_for_timeout(2600)
        return {"wallMs": round((time.perf_counter() - t0) * 1000, 2)}
    seg("post-stop-recovery", do_recovery)

    # 8 pure idle CPU window after full operations: save export first, reset probe, wait 2200 ms without any segment
    export = page.evaluate("() => window.__A3_INTERACTION.export()")
    h.write_json(out / "interaction-export.json", export)
    page.evaluate("() => window.__A3_INTERACTION.reset()")
    idle_start_wall = time.time()
    page.wait_for_timeout(2300)
    idle_end_wall = time.time()
    idle_summary = page.evaluate("() => ({idle: window.__A3_INTERACTION.getSummary().idle, state: window.__A3_INTERACTION.getSummary().sampler, lt: window.__A3_INTERACTION.getSummary().longtasks})")
    rnd["idle"] = {"preIdleBaseline": pre_idle, "windowStartWall": idle_start_wall, "windowEndWall": idle_end_wall, "summary": idle_summary}
    rnd["rAFIdleHz"] = pre_idle.get("effectiveCeilingHz") if pre_idle else None
    m8 = dom_node_snapshot(page, "M8-stable-idle"); m8_res = resource_snapshot(page, "M8-stable-idle")
    rnd["steps"]["M8"] = m8; h.write_json(out / "resource-M8.json", m8_res)
    # saved backend state facts (outside browser timing)
    try:
        st = env.be.get_state(env.board)
        saved = (st.get("state") or {})
        saved_cards = saved.get("cards") or []
        moved = {cid: next(({"x": c.get("x"), "y": c.get("y")} for c in saved_cards if c.get("id") == cid), None) for cid in ([text_id] + (["s2-img-01"] if sc == "S2" else []))}
        rnd["savedBackendState"] = {"seq": saved.get("seq"), "counts": h.board_cards_count(st), "movedCards": moved}
    except Exception as ex:
        rnd["savedBackendState"] = {"error": str(ex)[:200]}
    rnd["exports"] = {"interaction": export}
    return rnd


def enter_measure(page, env, out, label, pfx="opening"):
    reset_and_configure_opening(page, env, env.layout["expectedVisibleImageAttachments"])
    before_wall = time.time()
    pt, click_wall = click_mode(page, CLICK_SEL)
    phase = wait_open_phase(page, 40.0)
    after_wall = time.time()
    # give observer callbacks (longtask) a brief chance; tiny pause only (not part of T9)
    page.wait_for_timeout(120)
    snap = json.loads(page.evaluate("() => window.__A3_OPENING.export()"))
    h.write_json(out / ((pfx + "-snapshot.json") if pfx != "opening" else "opening.json"), snap)
    marks = {}
    for m in snap.get("marks", []):
        if m.get("source") == "auto" and m.get("name") not in marks:
            marks[m["name"]] = {"t": m.get("t"), "detail": m.get("detail")}
    t0 = marks.get("T0", {}).get("t")
    origin = snap.get("clock", {}).get("timeOrigin")
    rel = {k: round(m["t"] - t0, 2) for k, m in marks.items() if t0 is not None and m.get("t") is not None}
    return {"label": label, "clickPoint": pt, "clickWall": click_wall, "beforeWall": before_wall, "afterWall": after_wall, "phase": phase, "timeOrigin": origin,
            "marks": marks, "relativeMs": rel, "derived": snap.get("derived"), "snap": snap, "snapshotPath": str((out / ("opening.json" if pfx == "opening" else (pfx + "-snapshot.json"))))}


def close_browser(br):
    try: br.close()
    except Exception: pass
