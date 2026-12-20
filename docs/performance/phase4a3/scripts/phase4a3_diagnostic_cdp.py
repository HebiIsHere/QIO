# -*- coding: utf-8 -*-
"""QIO Phase 4A3 supplementary diagnostic (NOT a formal sample): CDP-driven denser real input + independent operability check.
Uses the fixed verified A1 dist and backend; S2 layout only; one browser; one page. Stored under evidence/.
"""
from __future__ import annotations
import json, math, os, statistics, sys, time, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a3_harness as h
import phase4a3_actions as A
import phase4a3_runner_core as C
from playwright.sync_api import sync_playwright

RUN = Path(r"D:\qio-dev\_work\qio-phase4a3-run")
OUT = Path(r"D:\qio-dev\worktrees\qio-p4a3-lead\docs\performance\phase4a3\evidence\diagnostic-cdp-input")
OUT.mkdir(parents=True, exist_ok=True)


def cdp_move(cdp, x, y, button="left", buttons=1):
    cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": round(x, 2), "y": round(y, 2), "button": button, "buttons": buttons})


def cdp_wheel(cdp, x, y, delta_y):
    cdp.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": round(x, 2), "y": round(y, 2), "deltaX": 0, "deltaY": float(delta_y)})


def main():
    env = C.ScenarioEnv("S2", C.DIST_DEFAULT, C.SRC_DEFAULT, RUN, HERE.parent / "data", sys.executable)
    env.prepare(reset=False)
    doc = {"schema": "qio-a3-supplementary-diagnostic-v1", "purpose": "verify operability independently and test whether denser CDP input changes interaction smoothness; NOT a formal sample", "startedAt": h.now_iso(), "baseline": C.A1_SHA, "layout": "S2"}
    try:
        with sync_playwright() as pw:
            br, ctx, page, errs = C.new_page(pw, env, OUT)
            cdp = ctx.new_cdp_session(page)
            C.goto_conversation(page, env)
            page.wait_for_timeout(300)
            # use opening probe to wait ready naturally; don't measure time as formal
            C.reset_and_configure_opening(page, env, env.layout["expectedVisibleImageAttachments"])
            pt, click_wall = C.click_mode(page, C.CLICK_SEL)
            phase = C.wait_open_phase(page, 40.0)
            page.wait_for_timeout(150)
            snap = json.loads(page.evaluate("() => window.__A3_OPENING.export()"))
            h.write_json(OUT / "opening-diagnostic.json", snap)
            doc["openingDiagPhase"] = phase; doc["openingDiagRelMs"] = {k: round(v, 2) for k, v in next((m["rel"] for m in [{"rel": {kk: vv["t"] - snap["marks"][0]["t"] for kk, vv in {m["name"]: m for m in snap["marks"] if m["source"] == "auto"}.items() if vv.get("t") is not None}}]), {}).items()} if snap.get("marks") else {}
            vs0 = A.view_dom_info(page); sv0 = A.read_state_view(page)
            # ---- INDEPENDENT operability check round 1: small blank pan via CDP real input -> tx/ty change
            time.sleep(0.25)
            # find blank point near centre-bottom of viewport
            pts = page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); const out=[]; for(const fy of [0.5,0.45,0.55,0.6,0.4,0.62,0.38]) for(const fx of [0.5,0.52,0.48,0.55,0.45,0.6,0.4]){ const x=Math.round(r.left+r.width*fx), y=Math.round(r.top+r.height*fy); const e=document.elementFromPoint(x,y); if(e&&!e.closest('article[data-im=\"card\"]')&&!e.closest('button')&&!e.closest('input')&&!e.closest('[contenteditable]')&&e.closest('.board-viewport')) out.push({x,y,fx,fy}); } return out; }""")
            doc["operability"] = {"blankCandidates": len(pts), "beforeView": sv0}
            if not pts: raise RuntimeError("no blank point for operability")
            p0 = pts[0]
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": p0["x"], "y": p0["y"], "button": "none"})
            time.sleep(0.05)
            cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": p0["x"], "y": p0["y"], "button": "left", "clickCount": 1})
            for k in range(1, 9):
                cdp_move(cdp, p0["x"] + 6 * k, p0["y"] + 4 * k); time.sleep(0.012)
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": p0["x"] + 48, "y": p0["y"] + 32, "button": "left", "clickCount": 1})
            time.sleep(0.25)
            sv1 = A.read_state_view(page); doc["operability"]["afterPanView"] = sv1
            doc["operability"]["panDeltaTx"] = round(sv1["tx"] - sv0["tx"], 2); doc["operability"]["panDeltaTy"] = round(sv1["ty"] - sv0["ty"], 2)
            doc["operability"]["panWorked"] = abs(sv1["tx"] - sv0["tx"]) > 10 and abs(sv1["ty"] - sv0["ty"]) > 8
            # undo-ish: drag back by -48,-32 to restore approx (not essential) and wait
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": p0["x"] + 48, "y": p0["y"] + 32, "button": "none"})
            cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": p0["x"] + 48, "y": p0["y"] + 32, "button": "left", "clickCount": 1})
            for k in range(1, 9): cdp_move(cdp, p0["x"] + 48 - 6 * k, p0["y"] + 32 - 4 * k); time.sleep(0.012)
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": p0["x"], "y": p0["y"], "button": "left", "clickCount": 1})
            time.sleep(0.3)
            sv2 = A.read_state_view(page); doc["operability"]["afterReturnView"] = sv2
            # click a visible test card -> confirm selected state changes
            before_sel = page.evaluate("() => [...document.querySelectorAll('article[data-im=\"card\"].selected')].map(e=>e.getAttribute('data-card-id'))")
            # choose card by centre point from actual DOM rect, click a non-interactive area near top-left of card (padding area), not its buttons
            cinfo = page.evaluate("""() => { const e=document.querySelector('article[data-im=\"card\"][data-card-id=\"s2-text-03\"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.left+r.width*0.5, y:r.top+r.height*0.5, w:r.width,h:r.height}; }""")
            if cinfo:
                cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cinfo["x"], "y": cinfo["y"], "button": "none"}); time.sleep(0.04)
                cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cinfo["x"], "y": cinfo["y"], "button": "left", "clickCount": 1}); time.sleep(0.03)
                cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cinfo["x"], "y": cinfo["y"], "button": "left", "clickCount": 1}); time.sleep(0.35)
            after_sel = page.evaluate("() => [...document.querySelectorAll('article[data-im=\"card\"].selected')].map(e=>e.getAttribute('data-card-id'))")
            doc["operability"]["selectedBefore"] = before_sel; doc["operability"]["selectedAfter"] = after_sel; doc["operability"]["selectionWorked"] = ("s2-text-03" in after_sel)
            # check view not later overwritten by init after 800ms
            time.sleep(0.8); sv3 = A.read_state_view(page); doc["operability"]["viewAfterWait800ms"] = sv3; doc["operability"]["notOverwrittenAfterInit"] = abs(sv3["tx"] - sv2["tx"]) < 1.0 and abs(sv3["ty"] - sv2["ty"]) < 1.0
            # ---- CDP dense-input interaction suite
            page.evaluate("() => window.__A3_INTERACTION.reset()")
            page.wait_for_timeout(900)
            pre_idle = page.evaluate("() => window.__A3_INTERACTION.getSummary().idle")
            page.evaluate("() => window.__A3_INTERACTION.reset()")
            results = []
            def run_seg(label, fn):
                st = page.evaluate("(l) => window.__A3_INTERACTION.startSegment(l)", label)
                try: a = fn()
                except Exception as ex: a = {"error": str(ex)[:400]}; traceback.print_exc()
                en = page.evaluate("(l) => window.__A3_INTERACTION.endSegment(l)", label)
                results.append({"label": label, "start": st, "end": en, "action": a})
                print("[cdp-seg]", label, "dur", en.get("durationMs"), "n", en["raf"]["samples"], "p50", en["raf"]["p50"], "p95", en["raf"]["p95"], "p95", en["raf"]["p99"], "max", en["raf"]["max"], "o33", en["raf"]["over33_3"], "o50", en["raf"]["over50"], "o100", en["raf"]["over100"], "o250", en["raf"]["over250"], "lt", en["longtasks"]["overlapCount"], "wall", a.get("wallMs"), "moves", a.get("moves"), flush=True)
            def dense_pan():
                # blank point consistent with earlier finder
                p = pts[0]; r=page.evaluate("() => document.querySelector('.board-viewport').getBoundingClientRect().toJSON()")
                # Use safe point if pts[0] lies under card now? recompute blank on current DOM
                p = page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(const fy of [0.5,0.45,0.55,0.62,0.38,0.68,0.32,0.72]) for(const fx of [0.5,0.55,0.45,0.6,0.4,0.65,0.35,0.3,0.7]){ const x=Math.round(r.left+r.width*fx), y=Math.round(r.top+r.height*fy); const e=document.elementFromPoint(x,y); if(e&&!e.closest('article[data-im=\"card\"]')&&!e.closest('button')&&!e.closest('input')&&!e.closest('[contenteditable]')&&e.closest('.board-viewport')) return {x,y}; } return null; }""")
                if not p: raise RuntimeError("no blank")
                t0 = time.perf_counter(); cdp.send("Input.dispatchMouseEvent", {"type":"mouseMoved","x":p["x"],"y":p["y"],"button":"none"}); time.sleep(0.02)
                cdp.send("Input.dispatchMouseEvent", {"type":"mousePressed","x":p["x"],"y":p["y"],"button":"left","clickCount":1})
                n=0
                try:
                    while (time.perf_counter()-t0)*1000 < 4000:
                        el=(time.perf_counter()-t0)*1000; a=el/600.0*2*math.pi
                        cdp_move(cdp, p["x"]+24*math.sin(a), p["y"]+18*math.cos(a)); n+=1; time.sleep(0.006)
                finally:
                    cdp.send("Input.dispatchMouseEvent", {"type":"mouseReleased","x":p["x"],"y":p["y"],"button":"left","clickCount":1})
                w=(time.perf_counter()-t0)*1000; time.sleep(0.1); return {"wallMs": round(w,1), "moves": n, "from":p, "viewAfter": A.read_state_view(page)}
            run_seg("cdp-pan-4s", dense_pan)
            def dense_drag(card_id, dur_ms=3000):
                box=page.evaluate("""(cid)=>{const e=document.querySelector('article[data-im=\"card\"][data-card-id=\"'+cid+'\"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};}""", card_id)
                if not box: raise RuntimeError("not mounted "+card_id)
                x=box["x"]+box["w"]*0.5; y=box["y"]+min(box["h"]*0.24,44.0)
                # move to target, press, oscillation radius 9px, 50Hz
                cdp.send("Input.dispatchMouseEvent", {"type":"mouseMoved","x":x,"y":y,"button":"none"}); time.sleep(0.025)
                cdp.send("Input.dispatchMouseEvent", {"type":"mousePressed","x":x,"y":y,"button":"left","clickCount":1})
                t0=time.perf_counter(); n=0
                try:
                    while (time.perf_counter()-t0)*1000 < dur_ms-60:
                        el=(time.perf_counter()-t0)*1000; a=el/450.0*2*math.pi
                        dx=10*math.sin(a); dy=-4*math.cos(a)-4
                        cdp_move(cdp, x+dx, y+dy); n+=1; time.sleep(0.006)
                    time.sleep(0.03)
                finally:
                    cdp.send("Input.dispatchMouseEvent", {"type":"mouseReleased","x":round(x+10*math.sin((time.perf_counter()-t0)*1000/450*2*math.pi),2),"y":round(y-4*math.cos((time.perf_counter()-t0)*1000/450*2*math.pi)-4,2),"button":"left","clickCount":1})
                w=(time.perf_counter()-t0)*1000; time.sleep(0.22)
                aft=page.evaluate("""(cid)=>{const e=document.querySelector('article[data-im=\"card\"][data-card-id=\"'+cid+'\"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};}""", chart_id if False else card_id)
                return {"wallMs": round(w,1), "moves": n, "before": box, "after": aft, "dxPx": round((aft["x"]-box["x"]),2) if aft else None, "dyPx": round((aft["y"]-box["y"]),2) if aft else None}
            run_seg("cdp-drag-text-3s", lambda: dense_drag("s2-text-01", 3000))
            run_seg("cdp-drag-image-3s", lambda: dense_drag("s2-img-01", 3000))
            def dense_zoom():
                ax, ay = 1540.0, 548.0
                cdp.send("Input.dispatchMouseEvent", {"type":"mouseMoved","x":ax,"y":ay,"button":"none"}); time.sleep(0.02)
                t0=time.perf_counter(); n=0; seen=[]
                while (time.perf_counter()-t0)*1000 < 4000:
                    sign = 1 if (n % 30) < 15 else -1
                    cdp_wheel(cdp, ax, ay, sign*5); n+=1
                    if n % 30 == 0: seen.append({"step":n,"tMs":round((time.perf_counter()-t0)*1000,1),"scale":A.read_state_view(page)["scale"]})
                    time.sleep(0.008)
                w=(time.perf_counter()-t0)*1000; time.sleep(0.2); return {"wallMs": round(w,1), "moves": n, "scaleAfter": A.read_state_view(page)["scale"], "scaleSamples": seen}
            run_seg("cdp-zoom-4s", dense_zoom)
            # reset zoom to 1 untimed then lite transition via dense CDP wheel
            for k in range(60):
                sv=A.read_state_view(page); cur=sv["scale"]
                if abs(cur-1.0)<0.02: break
                delta=-math.log(1.0/cur)/0.0015; delta=max(-100,min(100,delta)); cdp_wheel(cdp, 1540.0, 548.0, delta); time.sleep(0.03)
            time.sleep(0.4)
            def dense_lite():
                t0=time.perf_counter(); n=0; ax,ay=1540.0,548.0
                # zoom out with wheel chunks until <=0.30
                while (time.perf_counter()-t0)*1000 < 9000:
                    sv=A.read_state_view(page); cur=sv["scale"]
                    if cur<=0.295: break
                    delta=-math.log(max(0.29,0.29)/cur)/0.0015 if False else -math.log(0.29/cur)/0.0015
                    delta=max(-40,min(40,delta)); cdp_wheel(cdp, ax, ay, delta); n+=1; time.sleep(0.03)
                tz=time.perf_counter(); lw=C.wait_lite(page, 8000); t1=time.perf_counter()
                return {"zoomTo29Ms": round((tz-t0)*1000,1), "wheelEvents": n, "liteWait": lw, "wallMs": round((t1-t0)*1000,1), "view": A.read_state_view(page), "liteState": A.lite_snapshot(page)}
            run_seg("cdp-lite-out", dense_lite)
            # capture resource snapshot in lite
            rs_lite = page.evaluate("() => window.__A3_RESOURCES ? window.__A3_RESOURCES.snapshot() : null"); h.write_json(OUT / "resource-lite-cdp.json", rs_lite); doc["liteResources"] = {"url": rs_lite.get("url"), "decode": rs_lite.get("decode"), "dom": {k:rs_lite.get("dom",{}).get(k) for k in ("boardIdentity","cardDomImages","lite")}} if rs_lite else None
            def dense_restore():
                t0=time.perf_counter(); n=0; ax,ay=1540.0,548.0
                while (time.perf_counter()-t0)*1000 < 8000:
                    cur=A.read_state_view(page)["scale"]
                    if cur>=0.997: break
                    delta=-math.log(1.0/cur)/0.0015; delta=max(-40,min(40,delta)); cdp_wheel(cdp, ax, ay, delta); n+=1; time.sleep(0.03)
                t1=time.perf_counter(); wn=C.wait_normal(page, 8000); t2=time.perf_counter()
                dom=A.view_dom_info(page); vis=[c["id"] for c in dom["cards"] if c.get("visible") and c.get("cover")]
                wr=C.wait_visible_ready(page, vis, 25000) if vis else {"ok": True}; t3=time.perf_counter()
                return {"zoomToNormalMs": round((t1-t0)*1000,1), "wheelEvents": n, "waitNormal": wn, "waitImagesOk": bool(wr.get("ok")), "imagesReadyRelMs": round((wr.get("allComplete",wr.get("started",0))-wr.get("started",0)),1) if wr.get("ok") else None, "wallMs": round((t3-t0)*1000,1), "view": A.read_state_view(page), "domCards": dom["totalCards"], "imgCovers": sum(1 for c in dom["cards"] if c.get("cover")), "visibleImageCount": len([c for c in dom["cards"] if c.get("visible") and c.get("cover")])}
            run_seg("cdp-restore-normal", dense_restore)
            def dense_recovery():
                t0=time.perf_counter(); time.sleep(2.6); return {"wallMs": round((time.perf_counter()-t0)*1000,1)}
            run_seg("cdp-post-stop-recovery", dense_recovery)
            exp = page.evaluate("() => window.__A3_INTERACTION.export()"); h.write_json(OUT / "interaction-cdp-export.json", exp)
            page.evaluate("() => window.__A3_INTERACTION.reset()"); page.wait_for_timeout(2200)
            idle = page.evaluate("() => ({idle: window.__A3_INTERACTION.getSummary().idle, lt: window.__A3_INTERACTION.getSummary().longtasks})")
            exp8 = page.evaluate("() => window.__A3_INTERACTION.export()"); h.write_json(OUT / "interaction-cdp-export-after-idle.json", exp8)
            doc["segments"] = results; doc["preIdle"] = pre_idle; doc["postIdle"] = idle
            rs8 = page.evaluate("() => window.__A3_RESOURCES.snapshot()"); h.write_json(OUT / "resource-after-cdp.json", rs8)
            doc["savedBackendState"] = {"seq": env.be.get_state(env.board).get("state", {}).get("seq"), "cards": len(env.be.get_state(env.board).get("state", {}).get("cards", []))}
            doc["pageErrors"] = errs[:10]
            try: page.close(); ctx.close(); br.close()
            except Exception: pass
    except BaseException as ex:
        doc["error"] = str(ex)[:500]; doc["traceback"] = traceback.format_exc()[-3000:]; print("[diag error]", traceback.format_exc()[-1200:], flush=True)
    finally:
        env.stop()
    doc["endedAt"] = h.now_iso(); h.write_json(OUT / "diagnostic.json", doc)
    print("[diag done] error" if doc.get("error") else "[diag done]", flush=True)

if __name__ == "__main__":
    main()
