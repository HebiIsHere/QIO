from __future__ import annotations
import sys, json, argparse, copy, math
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

SCROLL_SEL='article[data-card-id="c0002"] [data-im="card-body"]'
def read_scroll(s, cid='c0002'):
    return s.page.evaluate("""(cid) => { const c=document.querySelector('article[data-card-id="'+cid+'"]'); if(!c) return {mounted:false}; const el=c.querySelector('[data-im=card-body]'); if(!el) return {mounted:true, body:false, state:c.getAttribute('data-card-state')}; return {mounted:true, body:true, state:c.getAttribute('data-card-state'), scrollTop:el.scrollTop, scrollHeight:el.scrollHeight, clientHeight:el.clientHeight, scrollWidth:el.scrollWidth, clientWidth:el.clientWidth, rect:(()=>{const r=el.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height};})()}; }""", cid)
def set_scroll_wheel(s, target, cid='c0002'):
    sc=read_scroll(s,cid); rect=sc.get('rect')
    if not rect: return sc
    p=s.page; ax=rect['x']+rect['w']/2; ay=rect['y']+min(rect['h']/2,120)
    p.mouse.move(ax,ay); p.wait_for_timeout(60)
    for _ in range(40):
        cur=read_scroll(s,cid).get('scrollTop',0)
        if abs(cur-target)<=1: break
        delta=max(-500,min(500,target-cur)); p.mouse.wheel(0,delta); p.wait_for_timeout(60)
    return read_scroll(s,cid)
def zoom_steps(s, target, anchor, max_steps=120):
    return safe_wheel_to_scale(s,target,anchor=anchor)

def setup(s, wide=False):
    pass

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); ap.add_argument('--fixture',default='probe'); ap.add_argument('--which',default='all'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe(); results={}
    with sync_playwright() as pw:
      def fresh(view):
        return Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view=view, settle_ms=2400)
      # Zoom out->in at scrollTop values
      for target in [0,100,350,'mid','bottom']:
        with fresh({'x':0,'y':0,'scale':1.0}) as s:
            st0=read_scroll(s); sh=st0.get('scrollHeight',0); ch=st0.get('clientHeight',0); maxs=max(0,sh-ch)
            tgt=maxs//2 if target=='mid' else maxs if target=='bottom' else min(target,maxs)
            sc=set_scroll_wheel(s,tgt); before=sc.get('scrollTop',0)
            anchor=(32,748)
            v1=zoom_steps(s,0.25,anchor); s.page.wait_for_timeout(500); low=read_scroll(s); snap_low=s.snap(); s.shot(out/(a.tag+'-r2-zoomout-'+str(target)+'.png'))
            v2=zoom_steps(s,1.0,anchor); s.page.wait_for_timeout(800); after=read_scroll(s); s.shot(out/(a.tag+'-r2-zoomin-'+str(target)+'.png'))
            row={'target':target,'asked':tgt,'before':before,'after':after.get('scrollTop'),'delta':None if after.get('scrollTop') is None else after.get('scrollTop')-before,'lowScale':round(v1['scale'],4),'lowMounted':low.get('mounted'),'lowState':low.get('state'),'lowDom':snap_low['domIds'],'restoredScale':round(v2['scale'],4),'afterMounted':after.get('mounted'),'state':after.get('state'),'scrollHeight':after.get('scrollHeight'),'clientHeight':after.get('clientHeight'),'saved':len(s.state.saved)}
            results['zoom_'+str(target)]=row; print(a.tag,'R2 zoom',json.dumps(row,ensure_ascii=False),flush=True)
        if a.which!='all' and a.which!='zoom': break
      # pan out -> back at 100% with scroll=350
      with fresh({'x':0,'y':0,'scale':1.0}) as s:
        sc=set_scroll_wheel(s,350); before=sc.get('scrollTop',0); vp=s.snap()['vp']; v0=s.view()
        # drag blank near bottom-left far leftwards to push c0002 out of exit buffer
        drag(s,[1200,720],[100,720],steps=14,delay_ms=18); s.page.wait_for_timeout(500); vmid=s.view(); mid=read_scroll(s); snapmid=s.snap()
        # pan back by opposite drag
        drag(s,[100,720],[1200,720],steps=14,delay_ms=18); s.page.wait_for_timeout(500); vback=s.view(); after=read_scroll(s); snapback=s.snap()
        row={'before':before,'midMounted':mid.get('mounted'),'midDom':snapmid['domIds'],'midView':vmid,'backView':vback,'after':after.get('scrollTop'),'delta':None if after.get('scrollTop') is None else after.get('scrollTop')-before,'afterState':after.get('state'),'afterDom':snapback['domIds'],'saved':len(s.state.saved)}
        results['pan']=row; print(a.tag,'R2 pan',json.dumps(row,ensure_ascii=False),flush=True); s.shot(out/(a.tag+'-r2-pan-back.png'))
      # 30 crossings at threshold 0.45/0.55: scroll=350 then alternate 0.60 / 0.40 30 times
      if a.which in ('all','cross'):
       with fresh({'x':0,'y':0,'scale':1.0}) as s:
        sc=set_scroll_wheel(s,350); before=sc.get('scrollTop',0); anchor=(32,748); trace=[]
        for i in range(30):
            target=0.40 if i%2==0 else 0.60
            v=zoom_steps(s,target,anchor); s.page.wait_for_timeout(120)
            tr={'i':i,'scale':round(v['scale'],3),'mounted':read_scroll(s).get('mounted'),'scrollTop':read_scroll(s).get('scrollTop')}
            if i in (0,1,2,3,29) or tr['mounted']: trace.append(tr)
        v=zoom_steps(s,1.0,anchor); s.page.wait_for_timeout(600); after=read_scroll(s)
        row={'before':before,'after':after.get('scrollTop'),'delta':None if after.get('scrollTop') is None else after.get('scrollTop')-before,'traceFirst':trace[:6],'traceLast':trace[-3:],'restoredScale':round(v['scale'],4),'saved':len(s.state.saved)}
        results['cross30']=row; print(a.tag,'R2 cross30',json.dumps({k:row.get(k) for k in ['before','after','delta','restoredScale']},ensure_ascii=False),flush=True); s.shot(out/(a.tag+'-r2-cross30-back.png'))
      # view-all: wide fixture with far card -> fitted low scale -> zoom back at card center
      if a.which in ('all','viewall'):
       wide=copy.deepcopy(fx); wide['cards'].append(card(20,'text','远处置于视图外的卡片，用于把“查看全部”的适配比例压到很低。',x=5200,y=2500,w=260,h=160))
       with Session(pw, Path(a.dist), wide, viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':1.0}) as s:
        s.page.wait_for_timeout(1100); sc=set_scroll_wheel(s,350); before=sc.get('scrollTop',0)
        btn=s.page.locator('[data-im="view-all"]').first; btn.click(timeout=4000); s.page.wait_for_timeout(1200); va=s.view(); low=read_scroll(s); snap=s.snap(); s.shot(out/(a.tag+'-r2-viewall.png'))
        # re-locate: zoom in at the card's current screen center
        c=next(x for x in wide['cards'] if x['id']=='c0002'); anch=[snap['vp']['x']+c['x']*va['scale']+va['x']+20, snap['vp']['y']+c['y']*va['scale']+va['y']-8]
        v2=zoom_steps(s,1.0,anch); s.page.wait_for_timeout(800); after=read_scroll(s)
        row={'viewAllScale':round(va['scale'],5),'lowMounted':low.get('mounted'),'lowScroll':low.get('scrollTop'),'lowDom':snap['domIds'],'before':before,'after':after.get('scrollTop'),'delta':None if after.get('scrollTop') is None else after.get('scrollTop')-before,'restoredScale':round(v2['scale'],4),'afterState':after.get('state'),'saved':len(s.state.saved)}
        results['viewall']=row; print(a.tag,'R2 viewall',json.dumps(row,ensure_ascii=False),flush=True); s.shot(out/(a.tag+'-r2-viewall-back.png'))
    (out/(a.tag+'-r2-results.json')).write_text(json.dumps(results,ensure_ascii=False,indent=2,default=str),encoding='utf8')
if __name__=='__main__': main()