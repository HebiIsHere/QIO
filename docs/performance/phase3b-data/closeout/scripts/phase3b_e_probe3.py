from __future__ import annotations
import sys, json, argparse, copy, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def read_sel(s):
    return s.page.evaluate("() => [...document.querySelectorAll('article[data-im=\"card\"]')].filter(e=>e.classList.contains('selected')).map(e=>e.getAttribute('data-card-id'))")

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    fx=fixture_probe()
    with sync_playwright() as pw:
      def open_view(view, fixture=None):
        s=Session(pw, Path(a.dist), copy.deepcopy(fixture or fx), viewport=(1280,800), dpr=1.0, saved_view=view); s.__enter__(); s.page.wait_for_timeout(1000); return s
      # 25% single drag c0001: 120,80 screen delta
      with open_view({'x':0,'y':0,'scale':0.25}) as s:
        snap=s.snap(); c=snap['frames'].get('c0001'); print(a.tag,'25 frames',snap['frames'].keys(),'sel',read_sel(s),'saved',len(s.state.saved),'lite?',bool(snap.get('lite')))
        if c: pt=[c['x']+c['w']/2,c['y']+c['h']/2]
        else: pt=[28+ (60+130)*0.25, 98+(60+80)*0.25]
        print('drag pt',pt); s.page.mouse.move(pt[0],pt[1]); s.page.wait_for_timeout(60); s.page.mouse.down(); s.page.wait_for_timeout(70)
        for i in range(1,9): s.page.mouse.move(pt[0]+120*i/8,pt[1]+80*i/8); s.page.wait_for_timeout(30)
        s.page.mouse.up(); s.page.wait_for_timeout(500)
        st=s.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); print(a.tag,'drag25 c1',{k:c1[k] for k in ['x','y','w','h']},'view',s.view(),'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'selDOM',read_sel(s),'storeSel',st.get('selection'),'savedOps',[(w['method'],w['path']) for w in s.state.saved])
        s.shot(out/(a.tag+'-25-after-drag.png'))
      # 25% click then check selection
      with open_view({'x':0,'y':0,'scale':0.25}) as s:
        snap=s.snap(); c=snap['frames'].get('c0001'); pt=[c['x']+c['w']/2,c['y']+c['h']/2] if c else [73,138]
        s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(500); st=s.state.state
        print(a.tag,'click25 selDOM',read_sel(s),'storeSel',st.get('selection'),'saved',len(s.state.saved),'savedReasons',[w['body'].get('reason') for w in s.state.saved],'active',s.page.evaluate("() => ({tag:document.activeElement.tagName,cls:(document.activeElement.getAttribute('class')||'').slice(0,80)})"))
        s.shot(out/(a.tag+'-25-after-click.png'))
      # 40% click
      with open_view({'x':0,'y':0,'scale':0.4}) as s:
        snap=s.snap(); c=snap['frames'].get('c0001'); print(a.tag,'40 c1',c,'frames',snap['frames'].keys(),'saved',len(s.state.saved)); pt=[c['x']+c['w']/2,c['y']+c['h']/2]
        s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(450); st=s.state.state
        print(a.tag,'click40 selDOM',read_sel(s),'storeSel',st.get('selection'),'saved',len(s.state.saved),'savedReasons',[w['body'].get('reason') for w in s.state.saved],'view',s.view(),'toolbar',s.snap().get('toolbar'))
        s.shot(out/(a.tag+'-40-after-click.png'))
      # 25% double click text card
      with open_view({'x':0,'y':0,'scale':0.25}) as s:
        snap=s.snap(); c=snap['frames'].get('c0001'); pt=[c['x']+c['w']/2,c['y']+c['h']/2] if c else [73,138]
        s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(45); s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(900); st=s.state.state
        print(a.tag,'dbl25 count',len(st['cards']),'added',[x['id'] for x in st['cards'] if x['id'] not in [y['id'] for y in fx['cards']]],'states',[(e['id'],e['st']) for e in s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")],'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'active',s.page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,60)})"))
        s.shot(out/(a.tag+'-25-after-dblclick.png'))
      # 25% reply card double click
      with open_view({'x':0,'y':0,'scale':0.25}) as s:
        snap=s.snap(); c=snap['frames'].get('c0003'); pt=[c['x']+c['w']/2,c['y']+c['h']/2] if c else [28+(900+150)*0.25,98+(60+100)*0.25]
        s.page.mouse.dblclick(pt[0],pt[1]); s.page.wait_for_timeout(900); st=s.state.state
        print(a.tag,'dbl reply25 count',len(st['cards']),'added',[x['id'] for x in st['cards'] if x['id'] not in [y['id'] for y in fx['cards']]],'states',[(e['id'],e['st']) for e in s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")],'saved',len(s.state.saved),'reasons',[w['body'].get('reason') for w in s.state.saved],'active',s.page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,60)})"))
        s.shot(out/(a.tag+'-25-after-dblclick-reply.png'))
if __name__=='__main__': main()
