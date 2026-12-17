from __future__ import annotations
import sys, json, argparse, copy
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); ap.add_argument('--scale',default='0.25'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe(); sc=float(a.scale)
    with sync_playwright() as pw:
      s=Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':sc}); s.__enter__(); s.page.wait_for_timeout(900)
      snap=s.snap(); v=s.view(); c=next(x for x in fx['cards'] if x['id']=='c0001'); vp=snap['vp']
      pt=[vp['x']+c['x']*v['scale']+v['x']+c['w']*v['scale']/2, vp['y']+c['y']*v['scale']+v['y']+c['h']*v['scale']/2]
      print('pt',pt,'vp',vp,'v',v,'dom',snap['domIds'])
      s.page.evaluate("() => { window.__ev=[]; for (const t of ['pointerdown','pointermove','pointerup','click','dblclick','mousedown','mouseup']) window.addEventListener(t, e => { if (window.__ev.length<80) window.__ev.push({t, target:e.target.tagName+'.'+(e.target.className||'').toString().slice(0,40), id:e.target.getAttribute&&e.target.getAttribute('data-card-id'), x:e.clientX,y:e.clientY, defaultPrevented:e.defaultPrevented}); }, true); }")
      s.page.mouse.move(pt[0],pt[1]); s.page.wait_for_timeout(60); s.page.mouse.down(); s.page.wait_for_timeout(80)
      for i in range(1,7): s.page.mouse.move(pt[0]+10*i,pt[1]+6*i); s.page.wait_for_timeout(45)
      mid=s.snap(); print('MID view',s.view(),'vpClass',s.page.evaluate("() => document.querySelector('.board-viewport').className"),'surface',s.page.evaluate("() => document.querySelector('.board-surface').className"));
      print('MID frame c1', mid['frames'].get('c0001'),'style', s.page.evaluate("() => {const e=document.querySelector('[data-card-id=c0001]'); return e? {style:e.getAttribute('style'), cls:e.className}:null}"))
      s.page.mouse.up(); s.page.wait_for_timeout(500); print('UP state c1', next(x for x in s.state.state['cards'] if x['id']=='c0001')['x'], 'saved', len(s.state.saved))
      print('EVENTS', json.dumps(s.page.evaluate('() => window.__ev'),ensure_ascii=False)[:4000])
if __name__=='__main__': main()