from __future__ import annotations
import sys, json, argparse, copy, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def own_sel(page):
    return page.evaluate("() => [...document.querySelectorAll('article[data-im=\\\"card\\\"]')].filter(e=>e.classList.contains('is-selected')).map(e=>e.getAttribute('data-card-id'))")

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='B'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    fx=fixture_probe(); res={}
    with sync_playwright() as pw:
      def fresh(view, fixture=None, tag_suffix=''):
        s=Session(pw, Path(a.dist), copy.deepcopy(fixture or fx), viewport=(1280,800), dpr=1.0, saved_view=view)
        s.__enter__(); s.page.wait_for_timeout(700); return s
      # 25% B
      with fresh({'x':0,'y':0,'scale':0.25}) as s:
        snap=s.snap(); print('B 25 view',s.view(),'dom',snap['domIds'],'lite',snap.get('lite')); c=snap['frames'].get('c0001')
        pt=[c['x']+c['w']/2,c['y']+c['h']/2]; print('c1',c,'sel_before',own_sel(s.page),'saved',len(s.state.saved))
        s.page.mouse.move(pt[0],pt[1]); s.page.mouse.down(); s.page.wait_for_timeout(70); s.page.mouse.move(pt[0]+30,pt[1]+20,steps=5); s.page.wait_for_timeout(60); s.page.mouse.move(pt[0]+60,pt[1]+40,steps=5); s.page.wait_for_timeout(70); s.page.mouse.up(); s.page.wait_for_timeout(450)
        st=s.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); print('B drag25 view',s.view(),'c1',{k:c1[k] for k in ['x','y','w','h']},'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'sel',own_sel(s.page),'storeSel',st.get('selection'))
        s.shot(out/'B-25-after-drag.png')
      with fresh({'x':0,'y':0,'scale':0.4}) as s:
        snap=s.snap(); print('B 40 view',s.view(),'dom',snap['domIds'],'lite',snap.get('lite')); c=snap['frames'].get('c0001'); pt=[c['x']+c['w']/2,c['y']+c['h']/2]
        s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(400); print('B click40 sel',own_sel(s.page),'storeSel',s.state.state.get('selection'),'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'view',s.view(),'toolbar',s.snap().get('toolbar'))
        s.shot(out/'B-40-after-click.png')
      with fresh({'x':0,'y':0,'scale':0.25}) as s:
        snap=s.snap(); c=snap['frames'].get('c0001'); pt=[c['x']+c['w']/2,c['y']+c['h']/2]
        s.page.mouse.click(pt[0],pt[1],click_count=1); s.page.wait_for_timeout(40); s.page.mouse.click(pt[0],pt[1],click_count=1); s.page.wait_for_timeout(800)
        st=s.state.state; print('B dbl25 count',len(st['cards']),'states',[(e.get('id'),e.get('st')) for e in s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")],'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'active',s.page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,60)})"))
        s.shot(out/'B-25-after-dblclick.png')
      with fresh({'x':0,'y':0,'scale':0.25}) as s:
        # click on reply card c0003 at 25
        snap=s.snap(); c=snap['frames'].get('c0003'); print('c3',c); pt=[c['x']+c['w']/2,c['y']+c['h']/2]
        s.page.mouse.dblclick(pt[0],pt[1]); s.page.wait_for_timeout(800); st=s.state.state; print('B dbl reply25 count',len(st['cards']),'states',[(e.get('id'),e.get('st')) for e in s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")],'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'active',s.page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,60)})"))
        s.shot(out/'B-25-after-dblclick-reply.png')
if __name__=='__main__': main()
