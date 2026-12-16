import argparse, asyncio, datetime, json, platform, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import canvas_probe as cp
from playwright.async_api import async_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--distB", type=Path, required=True)
ap.add_argument("--distT", type=Path, required=True)
ap.add_argument("--out", type=Path, required=True)
ap.add_argument("--scenarios", default="s500x100,s1000x200,s1000x0,s1000x200x0,s1000x200x520")
ap.add_argument("--blocks", type=int, default=5)
ap.add_argument("--warmup", type=int, default=1)
ap.add_argument("--chrome", default=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
ap.add_argument("--viewport", default="1600x900")
ap.add_argument("--view", default="0,0,1")
ap.add_argument("--headed", action="store_true")
a = ap.parse_args()
cp.args = argparse.Namespace(dist=None, chrome=a.chrome, out=a.out, mode="matrix", rounds=a.blocks, warmup=a.warmup, scenario="", scenarios="", view=a.view, headed=a.headed, viewport=a.viewport, actions="dragCard,dragGroup,pan,zoom", reuse=False, action_order="", reuse_count=3)

async def main():
    a.out.parent.mkdir(parents=True, exist_ok=True)
    data = {"meta": {"startedAt": datetime.datetime.now().isoformat(), "distB": str(a.distB), "distT": str(a.distT), "blocks": a.blocks, "warmup": a.warmup, "viewport": a.viewport, "order": "warmup B,T; blocks B,T,T,B"}, "samples": [], "warmups": [], "errors": []}
    def save(): a.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    save()
    with cp.serve(a.distB) as urlB, cp.serve(a.distT) as urlT:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=a.chrome, headless=not a.headed, args=["--disable-dev-shm-usage", "--no-first-run"])
            data["meta"]["browser"] = browser.version
            try:
                for sc in a.scenarios.split(","):
                    for ver in ["B", "T"]:
                        for wi in range(a.warmup):
                            try:
                                r = await asyncio.wait_for(cp.one_page(browser, urlB if ver == "B" else urlT, sc, "", ["dragCard", "dragGroup", "pan", "zoom"]), timeout=120)
                                r.update(scenario=sc, version=ver, warmup=True, round=wi)
                                data["warmups"].append(r); save()
                                print("WARM", sc, ver, round(r["mountResult"].get("mountStableMs", -1)), flush=True)
                            except Exception as ex:
                                data["errors"].append({"scenario": sc, "version": ver, "warmup": True, "error": str(ex)[:300]}); save(); print("ERR warm", sc, ver, repr(ex)[:200], flush=True)
                    for block in range(a.blocks):
                        for ver in ["B", "T", "T", "B"]:
                            try:
                                r = await asyncio.wait_for(cp.one_page(browser, urlB if ver == "B" else urlT, sc, "", ["dragCard", "dragGroup", "pan", "zoom"]), timeout=120)
                                r.update(scenario=sc, version=ver, block=block, warmup=False)
                                data["samples"].append(r); save()
                                acts = r["actions"]
                                print(sc, block, ver, round(r["mountResult"].get("mountStableMs", -1)), [(round(acts[k]["ms"]) if acts[k].get("ms") is not None else "N/A") for k in ("dragCard", "dragGroup", "pan", "zoom")], flush=True)
                            except Exception as ex:
                                data["errors"].append({"scenario": sc, "version": ver, "block": block, "error": str(ex)[:300]}); save(); print("ERR", sc, block, ver, repr(ex)[:240], flush=True)
            finally:
                await browser.close()
    data["meta"]["finishedAt"] = datetime.datetime.now().isoformat(); save()

if __name__ == "__main__":
    asyncio.run(main())
