"""Agent E real Windows Tauri Release + WebView2 acceptance runner (CDP attach).

Requires a running Tauri Release build launched with WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS
containing --remote-debugging-port=<port> (e.g. 9333). This script does NOT build or launch
the app; it attaches to the real WebView2 via CDP, seeds an isolated board through the real
backend API using the Tauri IPC backend_info token (token stays in memory), reloads, captures
WebView2 screenshots + DOM/Canvas evidence, and computes independent expected sets.

Usage: py -3.12 phase3b_e_webview2.py --cdp http://127.0.0.1:9333 --out ../visual/e-webview2 --scenario basic
"""
from __future__ import annotations
import argparse, asyncio, json, sys, time, urllib.request, urllib.error
from pathlib import Path
from phase3b_e_visual import (READ_JS, CANVAS_OBSERVE_JS, fixture_basic, fixture_mixed, fixture_large, fixture_b2,
                              State, expected_for_snapshot, expected_state_brief, classify, data_loss_check,
                              screenshot_image, sample_region, save_result, tally, BOARD_ID, BOARD_ID2)
from phase3b_e_expected import ExpectedTracker

async def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--cdp",default="http://127.0.0.1:9333"); ap.add_argument("--out",required=True,type=Path); ap.add_argument("--scenario",default="basic"); ap.add_argument("--view",default="0,0,1"); ap.add_argument("--board-id",default=None); ap.add_argument("--no-seed",action="store_true")
    a=ap.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    from playwright.async_api import async_playwright
    result={"meta":{"startedAt":time.strftime("%Y-%m-%dT%H:%M:%S"),"evidenceLevel":"webview2-cdp (real Tauri Release WebView2 content screenshot)","cdp":a.cdp,"scenario":a.scenario},"runs":[],"errors":[]}
    async with async_playwright() as pw:
        browser=await pw.chromium.connect_over_cdp(a.cdp,timeout=15000)
        ctx=browser.contexts[0]; page=ctx.pages[0]
        result["meta"]["browser"]=browser.version
        # ensure observer installed for future frames
        try: await page.evaluate(CANVAS_OBSERVE_JS)
        except Exception as e: result["errors"].append("observer:"+str(e)[:200])
        info=await page.evaluate("async()=>await window.__TAURI_INTERNALS__.invoke('qio_backend_info')")
        port=info["port"]; token=info["token"]
        def req(path,data=None,method=None):
            r=urllib.request.Request("http://127.0.0.1:%d%s"%(port,path),data=None if data is None else json.dumps(data).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+token},method=method or ("POST" if data is not None else "GET"))
            try:
                with urllib.request.urlopen(r,timeout=30) as fh: return json.loads(fh.read() or b"{}")
            except urllib.error.HTTPError as ex:
                raise RuntimeError("HTTP %s %s: %s"%(ex.code,path,ex.read().decode("utf8","ignore")[:300]))
        boards=req("/api/interactive/boards").get("boards",[])
        bid=a.board_id or (boards[0]["id"] if boards else None)
        if not bid:
            bid=req("/api/interactive/boards",{"title":"E 独立验收板"})["board"]["id"]
        raw = fixture_mixed() if a.scenario=="mixed" else (fixture_large(2000) if a.scenario=="large-2000" else fixture_basic())
        raw["boardId"]=bid
        if not a.no_seed:
            cur=req("/api/interactive/boards/%s/state"%bid); seq=int(cur.get("seq") or 0); raw["seq"]=seq
            res=req("/api/interactive/boards/%s/state"%bid,{"state":raw,"reason":"phase3b-e-independent-acceptance"},method="PUT")
            result["meta"]["seed"]={"boardId":bid,"cards":len(raw["cards"]),"ok":res.get("ok"),"seq":res.get("seq")}
        vx,vy,vs=[float(v) for v in a.view.split(",")]
        await page.evaluate("([bid,x,y,s])=>{try{localStorage.setItem('qio-board-view:'+bid, JSON.stringify({x,y,scale:s}));}catch(e){}}",[bid,vx,vy,vs])
        await page.reload(wait_until="domcontentloaded"); await page.wait_for_timeout(2500)
        try: await page.evaluate(CANVAS_OBSERVE_JS)
        except Exception: pass
        await page.wait_for_timeout(700)
        shot=a.out/(a.scenario+"-webview2.png"); png=await page.screenshot(path=str(shot))
        dom=await page.evaluate(READ_JS)
        recs=await page.evaluate("() => { const x=window.__p3beCanvas; return x ? x.records.splice(0,x.records.length) : []; }")
        snap={"dom":dom,"state":raw,"input":{"view":{"x":vx,"y":vy,"scale":vs},"size":dom["inner"]},"canvasOpTally":tally(recs),"canvasRecordsSample":recs[:150],"screenshot":str(shot)}
        expected=expected_for_snapshot(snap,raw,{"x":vx,"y":vy,"scale":vs},dom["inner"])
        cls=classify(snap,expected,{"x":vx,"y":vy,"scale":vs},dom["inner"])
        # backend re-read: business data loss check
        after=req("/api/interactive/boards/%s/state"%bid).get("state",{})
        loss=data_loss_check(raw,after,[])
        row={"scenario":a.scenario,"screenshot":str(shot),"classification":cls,"expected":expected_state_brief(expected),"dataLoss":loss,"dom":dom,"canvasOpTally":snap["canvasOpTally"],"canvasRecordsSample":recs[:60],"errors":[]}
        result["runs"].append(row); save_result(a.out,result)
        print(json.dumps({"scenario":a.scenario,"screenshot":str(shot),"cards":cls["fullMountedCards"],"expectedVisible":cls["expectedVisibleCards"],"domVisible":cls["actualVisibleCards"],"lite":cls["liteCanvasPresent"],"missing":cls["missingVisibleCards"],"dataLoss":loss["dataLoss"]},ensure_ascii=False))
        await browser.close()

if __name__=="__main__":
    asyncio.run(main())