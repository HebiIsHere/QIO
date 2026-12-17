from __future__ import annotations
import sys, json, argparse, copy
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='B'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe()
    with sync_playwright() as pw:
      with Session(pw, Path(a.dist), fx, viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':1.0}) as s:
        s.page.wait_for_timeout(1300); snap=s.snap()
        print(a.tag,'dom',snap['domIds'],'titles',json.dumps(snap.get('titles'),ensure_ascii=False)); s.shot(out/(a.tag+'-r3-100.png'))
        # Find any board switcher controls: list data-im attributes of buttons/selects
        ctl=s.page.evaluate("() => ({buttons:[...document.querySelectorAll('button')].map(b=>b.getAttribute('data-im')+'|'+(b.getAttribute('aria-label')||'')+'|'+(b.textContent||'').trim().slice(0,30)).slice(0,80), selects:[...document.querySelectorAll('select')].map(e=>e.getAttribute('data-im')+'|'+(e.getAttribute('aria-label')||'')), inputs:[...document.querySelectorAll('input')].map(e=>e.getAttribute('data-im')||e.type)})")
        print(a.tag,'controls',json.dumps(ctl,ensure_ascii=False)[:2500])
        (out/(a.tag+'-controls.json')).write_text(json.dumps(ctl,ensure_ascii=False,indent=1),encoding='utf8')
if __name__=='__main__': main()