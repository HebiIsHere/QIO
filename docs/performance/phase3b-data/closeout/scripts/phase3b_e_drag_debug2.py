from __future__ import annotations
import sys, json, argparse, copy
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); ap.add_argument('--scale',default='1.0'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe(); sc=float(a.scale)
    with sync_playwright() as pw:
      with Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':sc}, settle_ms=1200) as s:
        s.page.wait_for_timeout(1200); snap=s.snap(); v=s.view(); print(a.tag,'scale',v,'dom',snap['domIds'],'saved',len(s.state.saved),'errors',s.errors[:3])
        c=next(x for x in fx['cards'] if x['id']=='c0001'); vp=snap['vp']; pt=[vp['x']+c['x']*v['scale']+v['x']+c['w']*v['scale']/2, vp['y']+c['y']*v['scale']+v['y']+c['h']*v['scale']/2]
        print('pt',pt,'frame',snap['frames'].get('c0001'))
        s.page.evaluate("() => { window.__ev=[]; for (const t of ['pointerdown','pointermove','pointerup','click','dblclick']) window.addEventListener(t, e => { if (window.__ev.length<60) window.__ev.push({t, target:e.target.tagName+'.'+(e.target.className||'').toString().slice(0,30), id:e.target.getAttribute&&e.target.getAttribute('data-card-id'), x:e.clientX,y:e.clientY}); }, true); }")
        s.page.mouse.move(pt[0],pt[1]); s.page.wait_for_timeout(80); s.page.mouse.down(); s.page.wait_for_timeout(100)
        ddx=100*v['scale']; ddy=60*v['scale']
        for i in range(1,10): s.page.mouse.move(pt[0]+ddx*i/9, pt[1]+ddy*i/9); s.page.wait_for_timeout(35)
        mid=s.snap(); print('MID view',s.view(),'vpClass',s.page.evaluate("() => document.querySelector('.board-viewport').className"),'surface',s.page.evaluate("() => document.querySelector('.board-surface').className"),'frame',mid['frames'].get('c0001'))
        s.page.mouse.up(); s.page.wait_for_timeout(700); st=s.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); print('UP c1',{k:c1[k] for k in ['x','y','w','h']},'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'view',s.view())
        print('EVENTS',json.dumps(s.page.evaluate('() => window.__ev'),ensure_ascii=False)[:2500])
        s.shot(out/(a.tag+'-drag-debug-'+str(sc)+'.png'))
if __name__=='__main__': main()