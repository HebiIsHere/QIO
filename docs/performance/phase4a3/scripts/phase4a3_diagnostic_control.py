# -*- coding: utf-8 -*-
"""QIO Phase 4A3 supplemental input-method control: compares dense CDP pointer events on a plain static page
(no QIO code) vs the S2 board. PURPOSE: decide whether dense-input frame degradation is automation/browser overhead
or application-side work. Not a formal sample; stored under evidence/diagnostic-input-control/.
"""
from __future__ import annotations
import json, math, sys, time, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
import phase4a3_harness as h, phase4a3_actions as A, phase4a3_runner_core as C
from playwright.sync_api import sync_playwright
RUN = Path(r"D:\qio-dev\_work\qio-phase4a3-run"); OUT = HERE.parent / "evidence" / "diagnostic-input-control"; OUT.mkdir(parents=True, exist_ok=True)
CHROME = C.CHROME
PROBE = "(() => { window.__CTRL=[]; window.addEventListener('pointermove', e => { window.__CTRL.push(performance.now()); }, {capture:true, passive:true}); window.__seg=null; window.__d=[]; let prev=null; const tick=ts=>{ if(window.__seg){ if(prev!==null && ts>prev) window.__d.push(ts-prev); window.__seg.last=ts; prev=ts;} else prev=null; requestAnimationFrame(tick); }; requestAnimationFrame(tick); window.__startSeg=()=>{ window.__d=[]; window.__seg={start:performance.now()}; window.__CTRL=[]; prev=null; }; window.__stopSeg=()=>{ const e=performance.now(); window.__seg=null; const d=window.__d.slice().sort((a,b)=>a-b); const q=p=>d.length?d[Math.min(d.length-1,Math.floor(d.length*p))]:null; return {durMs:e-(window.__seg?window.__seg.start:0),n:d.length,p50:q(.5),p90:q(.9),p95:q(.95),p99:q(.99),max:d.length?d[d.length-1]:null,over33_3:d.filter(x=>x>33.3).length,over50:d.filter(x=>x>50).length,over100:d.filter(x=>x>100).length,moves:window.__CTRL.length}; }; })();"


def dense_pan(cdp, x, y, dur_ms=4000, period_ms=600, rx=24, ry=18, delay=0.003):
    t0 = time.perf_counter()
    cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"}); time.sleep(0.02)
    cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    n = 0
    try:
        while (time.perf_counter() - t0) * 1000 < dur_ms:
            el = (time.perf_counter() - t0) * 1000; a = el / period_ms * 2 * math.pi
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": round(x + rx * math.sin(a), 2), "y": round(y + ry * math.cos(a), 2), "button": "left", "buttons": 1})
            n += 1; time.sleep(delay)
    finally:
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    return {"wallMs": round((time.perf_counter() - t0) * 1000, 1), "moves": n, "receiveDelay": delay}


def one_pw(pw):
    return pw.chromium.launch(executable_path=CHROME, headless=True, args=["--no-first-run", "--disable-dev-shm-usage", "--enable-precise-memory-info"])


def main():
    doc = {"schema": "qio-a3-input-control-v1", "purpose": "CDP-dense input control on plain HTML page vs real S2 board", "startedAt": h.now_iso(), "tests": []}
    try:
        # --- static plain page control
        with sync_playwright() as pw:
            br = one_pw(pw); ctx = br.new_context(viewport={"width": 1656, "height": 1026}, device_scale_factor=1, service_workers="block"); page = ctx.new_page()
            page.set_content('<html><body style="margin:0"><div id="pad" style="position:fixed;left:0;top:0;width:100%;height:100%;background:#eef"></div><script>window.addEventListener("pointermove",e=>{window.__m=(window.__m||0)+1;});</script></body></html>')
            page.add_init_script(PROBE)
            # set_content already ran before add_init_script? add init only applies new navigations; evaluate probe directly instead
            page.evaluate("() => {" + PROBE.replace("(() => {", "").rsplit("})();", 1)[0] + "}")
            cdp = ctx.new_cdp_session(page)
            for rep in range(3):
                page.wait_for_timeout(300)
                page.evaluate("() => window.__startSeg()")
                a = dense_pan(cdp, 820.0, 520.0, dur_ms=4000)
                page.wait_for_timeout(120)
                s = page.evaluate("() => window.__stopSeg()")
                doc["tests"].append({"where": "plain-static-html", "repeat": rep, "action": a, "raf": s}); print("[ctrl plain]", a["moves"], s, flush=True)
            br.close()
        # --- real S2 board (fresh isolated data dir reuse tmp run data)
        env = C.ScenarioEnv("S2", C.DIST_DEFAULT, C.SRC_DEFAULT, RUN, HERE.parent / "data", sys.executable); env.prepare(reset=False)
        try:
            with sync_playwright() as pw:
                br, ctx, page, errs = C.new_page(pw, env, OUT)
                page_js = PROBE
                # PROBE is an init script after C.new_page; add via evaluate for current page
                page.evaluate("() => {" + PROBE.replace("(() => {", "").rsplit("})();", 1)[0] + "}")
                cdp = ctx.new_cdp_session(page)
                C.goto_conversation(page, env); page.wait_for_timeout(300)
                C.reset_and_configure_opening(page, env, env.layout["expectedVisibleImageAttachments"])
                C.click_mode(page, C.CLICK_SEL); C.wait_open_phase(page, 40.0); page.wait_for_timeout(300)
                # evaluate probe reset again after navigation was already done before; probe should exist in this doc? re-evaluate
                try: page.evaluate("() => window.__startSeg()")
                except Exception: page.evaluate("() => {" + PROBE.replace("(() => {", "").rsplit("})();", 1)[0] + "}"); 
                for rep in range(3):
                    # pick blank point dynamically each rep
                    pt = page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(const fy of [0.5,0.45,0.55,0.62,0.38,0.68,0.32,0.72]) for(const fx of [0.5,0.55,0.45,0.6,0.4,0.65,0.35,0.3,0.7]){const x=Math.round(r.left+r.width*fx), y=Math.round(r.top+r.height*fy); const e=document.elementFromPoint(x,y); if(e&&!e.closest('article[data-im=\"card\"]')&&!e.closest('button')&&!e.closest('input')&&!e.closest('[contenteditable]')&&e.closest('.board-viewport')) return {x,y}; } return null; }""")
                    page.evaluate("() => window.__startSeg()")
                    a = dense_pan(cdp, float(pt["x"]), float(pt["y"]), dur_ms=4000)
                    page.wait_for_timeout(120)
                    s = page.evaluate("() => window.__stopSeg()")
                    doc["tests"].append({"where": "qio-S2-board", "repeat": rep, "action": a, "raf": s, "point": pt, "viewAfter": A.read_state_view(page)}); print("[ctrl board]", rep, a["moves"], s, flush=True)
                    page.wait_for_timeout(300)
                doc["pageErrors"] = errs[:10]
                br.close()
        finally:
            env.stop()
    except BaseException as ex:
        doc["error"] = str(ex)[:500]; doc["traceback"] = traceback.format_exc()[-2500:]; print(traceback.format_exc()[-1200:], flush=True)
    doc["endedAt"] = h.now_iso(); h.write_json(OUT / "control.json", doc); print("[done]", flush=True)

if __name__ == "__main__":
    main()
