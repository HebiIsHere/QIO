from __future__ import annotations
import sys, json, argparse, copy
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='T'); ap.add_argument('--scale',default='1.0'); ap.add_argument('--wait',type=int,default=2500); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe(); sc=float(a.scale)
    with sync_playwright() as pw:
      with Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':sc}, settle_ms=1500) as s:
        s.page.wait_for_timeout(1500); snap=s.snap(); v=s.view(); print(a.tag,'scale',v,'dom',snap['domIds'],'saved',len(s.state.saved),'errors',s.errors[:3],'console',s.console[:3])
        c=next(x for x in fx['cards'] if x['id']=='c0001'); vp=snap['vp']; pt=[vp['x']+c['x']*v['scale']+v['x']+c['w']*v['scale']/2, vp['y']+c['y']*v['scale']+v['y']+c['h']*v['scale']/2]
        s.page.mouse.move(pt[0],pt[1]); s.page.wait_for_timeout(80); s.page.mouse.down(); s.page.wait_for_timeout(100)
        ddx=100*v['scale']; ddy=60*v['scale']
        for i in range(1,10): s.page.mouse.move(pt[0]+ddx*i/9, pt[1]+ddy*i/9); s.page.wait_for_timeout(40)
        mid=s.snap(); print('MID frame',mid['frames'].get('c0001'))
        s.page.mouse.up(); s.page.wait_for_timeout(a.wait); st=s.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); after=s.snap(); print('AFTER wait',a.wait,'c1',{k:c1[k] for k in ['x','y','w','h']},'frame',after['frames'].get('c0001'),'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'body',after['bodyText'][:120].replace('\n','|'))
        s.page.wait_for_timeout(2500); st=s.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); after=s.snap(); print('AFTER +2.5s c1',{k:c1[k] for k in ['x','y','w','h']},'frame',after['frames'].get('c0001'),'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'body',after['bodyText'][:160].replace('\n','|'))
        s.shot(out/(a.tag+'-drag-debug3-'+str(sc)+'.png'))
if __name__=='__main__': main()