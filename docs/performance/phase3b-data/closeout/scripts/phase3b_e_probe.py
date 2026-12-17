from __future__ import annotations
import sys, json, argparse, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--view',default='0,0,0.25'); ap.add_argument('--board',default='e_board1'); ap.add_argument('--wait',type=int,default=2600)
    a=ap.parse_args()
    dist=Path(a.dist); out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    saved=parse_view(a.view) if a.view else None
    try:
      with sync_playwright() as pw:
        with Session(pw, dist, fixture_probe(), viewport=(1280,800), dpr=1.0, saved_view=saved, board_id=BOARD_ID) as s:
            s.page.wait_for_timeout(a.wait)
            print('URL', s.page.url)
            print('ERRORS', s.errors[:8], s.console[:8])
            print('REQS', s.state.requests[:30])
            snap=s.snap()
            print('SNAP', json.dumps({k:snap.get(k) for k in ['vp','surface','href','domIds','allCanvases','titles','links','groups','activeEl']},ensure_ascii=False)[:3000])
            print('BODYTEXT', snap.get('bodyText','')[:800])
            s.shot(out/'probe.png')
            (out/'probe.json').write_text(json.dumps({'snap':snap,'errors':s.errors,'console':s.console,'reqs':s.state.requests,'saved':len(s.state.saved)},ensure_ascii=False,indent=2,default=str),encoding='utf8')
    except Exception as ex:
        print('EXC', traceback.format_exc()[:3000])
        raise
if __name__=='__main__': main()
