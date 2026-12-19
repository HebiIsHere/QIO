# -*- coding: utf-8 -*-
"""Measure real T background generation cost after first cache-miss 202 (A-empty and B scenarios), isolated from first-paint timing."""
from __future__ import annotations
import json, os, shutil, sys, time, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0,str(HERE))
import phase4a2_runtime as rt, phase4a2_instrument as inst, phase4a2_probe as p
from playwright.sync_api import sync_playwright
OUT=Path(r"D:\qio-dev\QIO_Phase4A2_Acceptance\gen-cost-1"); OUT.mkdir(parents=True,exist_ok=True)
fx=OUT/"fixtures"; manifest=rt.ensure_fixtures(fx, p.PIL_PY)
hook=OUT/"hook-inject"; hook.mkdir(exist_ok=True); (OUT/"hook-stats").mkdir(exist_ok=True)
(hook/"sitecustomize.py").write_text(inst.HOOK_SITECUSTOMIZE_SRC,encoding="utf-8")
fake=rt.start_fake_provider()
st=rt.StaticServer(Path(r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-f9bccfb4"))
b=rt.ProbeBackend("T",src=Path(r"D:\qio-dev\worktrees\qio-p4a2-lead\backend\src"),python=sys.executable,data_dir=OUT/"backend-data-T",out=OUT,hook_dir=hook,allowed_origins="http://127.0.0.1,http://localhost,http://tauri.localhost")
b.start(); b.seed(fake.server_port); ups=rt.upload_fixtures(b,fx,manifest,OUT); b.attach_map=ups["created"]; b.token="tok"
with sync_playwright() as pw:
    br=p.BrowserSession(pw,Path(r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-f9bccfb4"),st.url,b.token,b.port,OUT,"T")
    try:
        br.enter(); time.sleep(1.0); bid=p.target_board_id(b); b.board_id=bid
        results=[]
        for sc in ("A-empty","B"):
            # clean derived cache + restart backend; keep the topic-board binding and attachment rows (restart preserves DB)
            try: br.page.goto("about:blank", wait_until="load", timeout=15000)
            except Exception: pass
            time.sleep(0.25)
            cd=b.cache_dir()
            if cd.exists(): shutil.rmtree(cd, ignore_errors=True)
            b.restart(); time.sleep(0.4)
            # ensure board state still has cards (DB persisted)
            cards=p.build_cards(b.attach_map, sc); p.write_state(b,b.board_id,cards,note="gen-"+sc)
            before=rt.read_hook_stats(OUT,"T")
            r=br.enter(); t0=time.time()
            expected=["a-%d"%(i+1) for i in range(8)] if sc=="A-empty" else ["img-%d"%(i+1) for i in range(8)]
            wr=br.wait_images_ready(expected); t_ready=time.time()
            # Wait until all previews are generated and cached (HTTP poll 200 for each expected attachment at tier 512), up to 60s.
            aids=[b.attach_map["img01"]["attachmentId"]] if sc=="A-empty" else [b.attach_map["img%02d"%(i+1)]["attachmentId"] for i in range(8)]
            t_gen_start=time.time(); poll=[]
            deadline=time.time()+60
            while time.time()<deadline:
                info=[rt.http_image_preview(b,aid,512) for aid in aids]
                poll.append({"t":time.time(),"statuses":[x.get("status") for x in info]})
                if all(x.get("status")==200 for x in info): break
                time.sleep(0.25)
            t_gen_done=time.time()
            after=rt.read_hook_stats(OUT,"T")
            delta=rt.hook_delta(before,after,t0,t_gen_done+0.3)
            allvals=after or {}
            results.append({"scenario":sc,"openToReadyMs":round((t_ready-r["t_click"])*1000,2),"genAllDoneAfterClickMs":round((t_gen_done-r["t_click"])*1000,2),"genAllDoneAfterReadyMs":round((t_gen_done-t_ready)*1000,2),"allPreviews200":all(x.get("status")==200 for x in info),"finalPreviews":info,"hookDeltaWindow":delta,"statsAfter":{"generateCalls":allvals.get("generateCalls"),"generateOk":allvals.get("generateOk"),"generateFailed":allvals.get("generateFailed"),"generatePeak":allvals.get("generatePeak"),"peaks":allvals.get("peaks"),"cache":(allvals.get("live") or {}).get("cache"),"scheduler":(allvals.get("live") or {}).get("scheduler")},"pollCount":len(poll)})
            print("[gen-cost]",sc,"openReady",results[-1]["openToReadyMs"],"genDoneAfterClick",results[-1]["genAllDoneAfterClickMs"],"delta",{k:delta.get(k) for k in ("previewGenerationCount","generationDurationMsTotal","peakConcurrentGenerations","sourceReadBytes","digestReadBytes","schedulerStatsDelta")},flush=True)
        (OUT/"gen-cost.json").write_text(json.dumps({"generatedAt":rt.now_iso(),"note":"real T background generation cost after first cache-miss 202; measured separately from first-paint timing; cache emptied and T backend restarted before each scenario; preview polling via real HTTP to 200; backend hook observes generate/probe/digest/source bytes; no production changes","results":results},ensure_ascii=False,indent=2),encoding="utf-8")
    finally:
        br.close()
st.stop(); b.stop(); fake.shutdown(); fake.server_close() if hasattr(fake,'server_close') else None
print("done", OUT/"gen-cost.json")
