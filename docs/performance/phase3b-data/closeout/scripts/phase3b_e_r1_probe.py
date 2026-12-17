from __future__ import annotations
import sys, json, argparse, copy, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def reset(s, fx, view):
    s.state.state = copy.deepcopy(fx); s.state.saved.clear(); s.state.posts.clear()
    s.page.evaluate("([k,v]) => { localStorage.setItem('qio-board-view:' + k, v); }", [BOARD_ID, json.dumps(view)])
    s.page.reload(wait_until='domcontentloaded'); s.page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000); s.page.wait_for_timeout(900)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    fx=fixture_probe(); res={}
    with sync_playwright() as pw:
      with Session(pw, Path(a.dist), fx, viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':0.25}) as s:
        def report(label, r):
            print('==',a.tag,label,json.dumps({k:r.get(k) for k in ['ok','note'] if k in r},ensure_ascii=False)); res[label]=r
        # 1) 25% drag c0001
        reset(s,fx,{'x':0,'y':0,'scale':0.25}); s.page.wait_for_timeout(500)
        snap=s.snap(); print('25 view',s.view(),'dom',snap['domIds'],'litepx',snap['litePixels'])
        c=snap['frames'].get('c0001'); pt=[c['x']+c['w']/2,c['y']+c['h']/2] if c else None
        print('c0001 frame at 25',c)
        if not c: c={'x':88,'y':158,'w':65,'h':40}; pt=[c['x']+c['w']/2,c['y']+c['h']/2]
        sel_before=s.page.evaluate("() => [...document.querySelectorAll('.board-surface article.card.is-selected')].map(e=>e.getAttribute('data-card-id'))")
        s.page.mouse.move(pt[0],pt[1]); s.page.wait_for_timeout(80); s.page.mouse.down(); s.page.wait_for_timeout(80)
        s.page.mouse.move(pt[0]+60,pt[1]+40,steps=6); s.page.wait_for_timeout(80); s.page.mouse.move(pt[0]+120,pt[1]+80,steps=6); s.page.wait_for_timeout(80); s.page.mouse.up(); s.page.wait_for_timeout(500)
        st=s.state.state; c1=next((x for x in st['cards'] if x['id']=='c0001'),None); c2=next((x for x in st['cards'] if x['id']=='c0002'),None)
        print('drag result view',s.view(),'c1',{k:c1.get(k) for k in ['x','y','w','h']},'saved',len(s.state.saved),'sel',s.page.evaluate("() => [...document.querySelectorAll('.board-surface article.card.is-selected')].map(e=>e.getAttribute('data-card-id'))"))
        s.shot(out/(a.tag+'-25-after-drag.png'))
        # 2) 40% click c0001
        reset(s,fx,{'x':0,'y':0,'scale':0.4}); s.page.wait_for_timeout(400); snap=s.snap(); print('40 view',s.view(),'dom',snap['domIds'],'litepx',snap['litePixels']); c=snap['frames'].get('c0001'); print('40 c0001',c,'titles',snap.get('titles'))
        if c: pt=[c['x']+c['w']/2,c['y']+c['h']/2]; s.page.wait_for_timeout(50); s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(350)
        print('click40 selectedDOM',s.page.evaluate("() => [...document.querySelectorAll('.board-surface article.card.is-selected')].map(e=>e.getAttribute('data-card-id'))"),'saved',len(s.state.saved), 'storeSel', s.state.state.get('selection'))
        s.shot(out/(a.tag+'-40-after-click.png'))
        # 3) 25% dblclick c0001
        reset(s,fx,{'x':0,'y':0,'scale':0.25}); s.page.wait_for_timeout(400); snap=s.snap(); c=snap['frames'].get('c0001'); print('25 dbl c0001',c,'px',snap['litePixels'])
        pt=[c['x']+c['w']/2,c['y']+c['h']/2] if c else [120,178]
        s.page.mouse.dblclick(pt[0],pt[1]); s.page.wait_for_timeout(900)
        st=s.state.state; print('after dbl 25: count',len(st['cards']),'ids',[x['id'] for x in st['cards']],'c1',{k:next(x for x in st['cards'] if x['id']=='c0001').get(k) for k in ['x','y','w','h']},'saved',len(s.state.saved),'saved_ops',[ (w['method'],w['body'].get('reason','')) for w in s.state.saved][:5])
        print('states',s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))"),'active',s.page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:document.activeElement.getAttribute('class')})"))
        s.shot(out/(a.tag+'-25-after-dblclick.png'))
        # 4) 25% blank double-click
        reset(s,fx,{'x':0,'y':0,'scale':0.25}); s.page.wait_for_timeout(400);
        s.page.mouse.dblclick(600, 420); s.page.wait_for_timeout(900); st=s.state.state; print('dbl blank 25: count',len(st['cards']),'ids',[x['id'] for x in st['cards']][-2:],'saved',len(s.state.saved))
        s.shot(out/(a.tag+'-25-after-dblblank.png'))
        (out/(a.tag+'-r1-probe.json')).write_text(json.dumps(res,ensure_ascii=False,indent=2,default=str),encoding='utf8')
if __name__=='__main__': main()
