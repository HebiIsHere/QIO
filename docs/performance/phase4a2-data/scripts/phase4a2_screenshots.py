# -*- coding: utf-8 -*-
"""Phase 4A2 screenshot/visual probe: B and T paired screenshots for normal images, lite, restored, transparent, EXIF, long/portrait, detail, text/lines."""
from __future__ import annotations
import json, sys, time, traceback, shutil
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0,str(HERE))
import phase4a2_runtime as rt, phase4a2_instrument as inst
from phase4a2_probe import BrowserSession, write_state, target_board_id, zoom_to, wait_lite_painted, wait_frames, image_card, text_card, build_cards, PIL_PY, VIEWPORT, DPR
from playwright.sync_api import sync_playwright
OUT=Path(r"D:\qio-dev\QIO_Phase4A2_Acceptance\shots-1"); SHOTS=HERE.parent/"screenshots"; SHOTS.mkdir(parents=True,exist_ok=True)
fx=OUT/"fixtures"; manifest=rt.ensure_fixtures(fx,PIL_PY)
fake=rt.start_fake_provider()
allowed="http://127.0.0.1,http://localhost,http://tauri.localhost"
def cards_all(up):
    cards=[]
    for i in range(8):
        m=up["img%02d"%(i+1)]; cards.append(image_card("img-%d"%(i+1),m["attachmentId"],60+(i%4)*296,70+(i//4)*225,w=260,h=195,display={"width":m["displayWidth"],"height":m["displayHeight"],"aspectRatio":round(m["displayWidth"]/m["displayHeight"],6)},size=m.get("size",0)))
    # special row at y=600 (visible in 900px viewport)
    specs=[("portrait",100,600,140,210),("long",360,600,90,450),("transparent",560,600,260,174),("exif",930,600,140,210),("text",1180,600,260,195),("lines",60,1100,260,195)]
    for key,x,y,w,h in specs:
        m=up[key]; cards.append(image_card("sp-"+key,m["attachmentId"],x,y,w=w,h=h,display={"width":m["displayWidth"],"height":m["displayHeight"],"aspectRatio":round(m["displayWidth"]/m["displayHeight"],6)},size=m.get("size",0)))
    return cards
def run():
    envs={}
    for role,dist,src in (("B",r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4",r"D:\qio-dev\worktrees\qio-p4a1-lead\backend\src"),("T",r"D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-f9bccfb4",r"D:\qio-dev\worktrees\qio-p4a2-lead\backend\src")):
        st=rt.StaticServer(Path(dist))
        b=rt.ProbeBackend(role,src=Path(src),python=sys.executable,data_dir=OUT/("backend-data-"+role),out=OUT,hook_dir=None,allowed_origins=allowed); b.start(); b.seed(fake.server_port)
        ups=rt.upload_fixtures(b,fx,manifest,OUT); b.attach_map=ups["created"]
        envs[role]={"static":st,"backend":b,"dist":dist}
    shots=[]
    with sync_playwright() as pw:
        for role in ("B","T"):
            env=envs[role]; b=env["backend"]; st=env["static"]
            br=BrowserSession(pw,Path(env["dist"]),st.url,b.token,b.port,OUT,role)
            try:
                br.enter(); time.sleep(0.8); bid=target_board_id(b)
                cards=cards_all(b.attach_map)
                write_state(b,bid,cards,note="shots")
                if role=="T":
                    # warm previews for all visible specials at 512/256/128
                    ids=[m["attachmentId"] for m in b.attach_map.values()]
                    rt.warm_previews(b,[(aid,512) for aid in ids]+[(aid,256) for aid in ids]+[(aid,128) for aid in ids],out=OUT,label="shots-T-warm")
                br.enter(); time.sleep(2.5); wait_frames(br.page,2)
                def shot(name):
                    p=SHOTS/("%s-%s.png"%(role,name)); br.page.screenshot(path=str(p)); shots.append({"version":role,"name":name,"file":p.name,"bytes":p.stat().st_size,"bytesSha256":rt.sha256_file(p),"viewport":list(VIEWPORT),"dpr":DPR})
                shot("01-normal")
                # info for normal covers
                info=br.img_info()
                # zoom out to lite 0.29
                sc,k=zoom_to(br,0.29); lite=wait_lite_painted(br, ["img-%d"%(i+1) for i in range(8)], timeout_s=6); wait_frames(br.page,3); time.sleep(0.5); shot("02-lite-zoomout")
                # zoom in back
                sc2,k2=zoom_to(br,1.0); wr=br.wait_images_ready(["img-%d"%(i+1) for i in range(8)]); wait_frames(br.page,2); time.sleep(0.5); shot("03-restored")
                # detail: use wheel? click long card's detail/eye button if present; otherwise pick by selector
                p=br.page
                try:
                    # find card sp-long and its retry/eye button
                    eye=p.evaluate("""()=>{const e=document.querySelector('[data-im=\"card\"][data-card-id=\"sp-long\"]'); if(!e)return null; const b=e.querySelector('[data-im=card-cover-retry]')||e.querySelector('button[aria-label*=\"查看\"]')||[...e.querySelectorAll('button')].find(x=>x.textContent.includes('查看')||x.getAttribute('title')?.includes('查')); if(b){const r=b.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};} return null;}""")
                    if eye:
                        p.mouse.click(eye["x"],eye["y"]); time.sleep(1.5); wait_frames(p,2); shot("04-detail-long")
                        d=p.evaluate("""()=>{const i=document.querySelector('img[data-im=\"card-image-detail-img\"]'); return i?{w:i.naturalWidth,h:i.naturalHeight,complete:i.complete,src:(i.src||'').slice(0,40)}:null;}""")
                        shots[-1]["detailInfo"]=d
                        p.keyboard.press("Escape"); time.sleep(0.5)
                    else:
                        shots.append({"version":role,"skipped":"detail-long no eye button (unexpected)"})
                except Exception as ex:
                    shots.append({"version":role,"detailError":str(ex)[:200]})
                # scroll down a bit to show text/lines specials if not all visible? take normal2 after scroll
                p.mouse.move(800,450); p.mouse.wheel(0,0); time.sleep(0.3)
                # final summary info
                shots.append({"version":role,"info":{"openReadyImages":len(info),"sampleImgs":info[:3],"lite":lite,"restoredOk":wr.get("ok"),"p42Decode":br.snap().get("decodedTotals") if isinstance(br.snap(),dict) else None}})
            finally:
                br.close()
    for env in envs.values():
        try: env["static"].stop()
        except Exception: pass
        try: env["backend"].stop()
        except Exception: pass
    try: fake.shutdown(); fake.server_close()
    except Exception: pass
    (HERE.parent/"screenshot-manifest.json").write_text(json.dumps({"generatedAt":rt.now_iso(),"shots":shots,"note":"paired B/T production dist, same synthetic fixtures/260x195 cards at 100% then lite ~0.29 then restored; detail-long clicks fallback eye; screenshots are synthetic data only (no user files/tokens)"},ensure_ascii=False,indent=2),encoding="utf-8")
    print("shots done", len(shots))
if __name__=="__main__": run()
