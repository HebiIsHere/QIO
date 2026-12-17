from __future__ import annotations
import sys, json, argparse, copy, math, time
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def read_sel(s):
    return s.page.evaluate("() => [...document.querySelectorAll('article[data-im=\"card\"]')].filter(e=>e.classList.contains('selected')).map(e=>e.getAttribute('data-card-id'))")
def point_on_card(s, raw, cid, view=None, vp=None, off=(0.5,0.5)):
    snap=s.snap(); vp=vp or snap['vp']; v=view or s.view() or {'x':0,'y':0,'scale':1}
    c=next(x for x in raw['cards'] if x['id']==cid)
    return [vp['x']+c['x']*v['scale']+v['x']+c['w']*v['scale']*off[0], vp['y']+c['y']*v['scale']+v['y']+c['h']*v['scale']*off[1]]
def settle_scroll(s, target):
    el="article[data-card-id='c0002'] [data-im='card-body']"; p=s.page
    for _ in range(30):
        r=p.evaluate("""() => { const el=document.querySelector("article[data-card-id='c0002'] [data-im='card-body']"); if(!el) return null; return {top:el.scrollTop, rect:(()=>{const x=el.getBoundingClientRect();return {x:x.x,y:x.y,w:x.width,h:x.height};})()}; }""")
        if not r: return None
        if abs(r['top']-target)<=1: return r['top']
        p.mouse.move(r['rect']['x']+r['rect']['w']/2, r['rect']['y']+min(100,r['rect']['h']/2)); p.mouse.wheel(0, max(-500,min(500,target-r['top']))); p.wait_for_timeout(70)
    return p.evaluate("() => { const el=document.querySelector(\"article[data-card-id='c0002'] [data-im='card-body']\"); return el?el.scrollTop:null; }")
def scroll_top(s, cid='c0002'):
    return s.page.evaluate("""(cid) => { const el=document.querySelector("article[data-card-id='"+cid+"'] [data-im='card-body']"); return el?{top:el.scrollTop,state:document.querySelector("article[data-card-id='"+cid+"']").getAttribute('data-card-state'),sh:el.scrollHeight,ch:el.clientHeight}:null; }""", cid)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='B'); ap.add_argument('--mode',default='r1') ; a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe()
    with sync_playwright() as pw:
      browser=pw.chromium.launch(executable_path=EDGE, headless=True, args=['--no-first-run','--disable-dev-shm-usage'])
      srv=FixtureServer(fx, Path(a.dist)).__enter__()
      ctx=browser.new_context(viewport={'width':1280,'height':800}, device_scale_factor=1, service_workers='block')
      page=ctx.new_page(); errs=[]; page.on('pageerror', lambda e: errs.append(str(e)[:400])); page.on('console', lambda m: errs.append('console:'+m.text[:250]) if m.type=='error' else None)
      page.add_init_script("""(() => { try{localStorage.setItem('qio-board-hint-seen','1');}catch(e){} const O=window.fetch.bind(window); window.fetch=(i,o)=>{ let u; try{u=new URL(typeof i==='string'?i:(i&&i.url)||String(i),location.href);}catch(e){return O(i,o);} if(u.origin==='http://127.0.0.1:8734') return O(location.origin+u.pathname+u.search,o); return O(i,o); }; const ES=window.EventSource; if(ES) window.EventSource=class extends ES{constructor(u,o){try{const x=new URL(String(u),location.href); if(x.origin==='http://127.0.0.1:8734') u=location.origin+x.pathname+x.search;}catch(e){} super(u,o);}}; })();""")
      page.goto(srv.url+'/#/interactive', wait_until='domcontentloaded', timeout=30000); page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000); page.wait_for_timeout(900)
      class W:
        def __init__(self): self.page=page
        def snap(self): return page.evaluate(READ_JS)
        def shot(self,p): Path(p).parent.mkdir(parents=True,exist_ok=True); return page.screenshot(path=str(p))
        def view(self):
            d=page.evaluate("() => { const s=document.querySelector('.board-surface'); return s?getComputedStyle(s).transform:null; }"); import re; m=re.match(r'matrix\(([^)]+)\)', d or ''); v=[float(x) for x in m.group(1).split(',')] if m else None; return {'x':v[4],'y':v[5],'scale':v[0]} if v and v[0]>0 else None
      s=W()
      def reset(view):
        srv.state.state=copy.deepcopy(fx); srv.state.saved.clear(); srv.state.posts.clear(); srv.state.requests.clear()
        page.evaluate("([k,v]) => { try{localStorage.setItem('qio-board-view:'+k,v);}catch(e){} }", [BOARD_ID, json.dumps(view)])
        page.reload(wait_until='domcontentloaded', timeout=30000); page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000); page.wait_for_timeout(900)
      results={}
      if a.mode in ('r1','all'):
        rows=[]
        for spec in ['100','60','50','44','40','30','25','15','10','viewall']:
          target=1.0 if spec=='viewall' else int(spec)/100.0
          # click
          reset({'x':0,'y':0,'scale':target})
          if spec=='viewall': page.locator('[data-im="view-all"]').first.click(timeout=4000); page.wait_for_timeout(900)
          v=s.view(); snap=s.snap(); pt=point_on_card(s,fx,'c0001',v,snap['vp']); vp=snap['vp']; inside=vp['x']<=pt[0]<=vp['x']+vp['w'] and vp['y']<=pt[1]<=vp['y']+vp['h']
          got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds'],'liteCanvas':bool(snap.get('lite'))}
          page.mouse.click(pt[0],pt[1]); page.wait_for_timeout(420); got.update({'sel':read_sel(s),'stateSel':srv.state.state.get('selection'),'saved':len(srv.state.saved),'savedReasons':[w['body'].get('reason') for w in srv.state.saved]}); s.shot(out/(a.tag+'-r1-'+spec+'-click.png')); row={'op':'click','scale':spec,**got}; rows.append(row); print(a.tag,'click',spec,json.dumps({k:got.get(k) for k in ['measuredScale','sel','stateSel','saved','savedReasons']},ensure_ascii=False),flush=True)
          # drag
          reset({'x':0,'y':0,'scale':target})
          if spec=='viewall': page.locator('[data-im="view-all"]').first.click(timeout=4000); page.wait_for_timeout(900)
          v=s.view(); snap=s.snap(); pt=point_on_card(s,fx,'c0001',v,snap['vp']); vp=snap['vp']; inside=vp['x']<=pt[0]<=vp['x']+vp['w'] and vp['y']<=pt[1]<=vp['y']+vp['h']
          got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds']}
          ddx=100*v['scale']; ddy=60*v['scale']
          page.mouse.move(pt[0],pt[1]); page.mouse.down(); page.wait_for_timeout(60)
          for i in range(1,10): page.mouse.move(pt[0]+ddx*i/9, pt[1]+ddy*i/9); page.wait_for_timeout(28)
          page.mouse.up(); page.wait_for_timeout(520); v2=s.view(); st=srv.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); exp=[112.0,72.0]
          moved=abs(c1['x']-exp[0])<=2.5 and abs(c1['y']-exp[1])<=2.5
          got.update({'c1':{k:c1[k] for k in ['x','y','w','h']},'expected':exp,'movedToExpected':moved,'viewPanned':bool(abs(v2['x']-v['x'])>1 or abs(v2['y']-v['y'])>1),'viewBefore':v,'viewAfter':v2,'count':len(st['cards']),'saved':len(srv.state.saved),'savedReasons':[w['body'].get('reason') for w in srv.state.saved],'sel':read_sel(s)}); s.shot(out/(a.tag+'-r1-'+spec+'-drag.png')); row={'op':'drag','scale':spec,**got}; rows.append(row); print(a.tag,'drag',spec,json.dumps({k:got.get(k) for k in ['measuredScale','c1','movedToExpected','viewPanned','saved','savedReasons']},ensure_ascii=False),flush=True)
          # double click text card
          reset({'x':0,'y':0,'scale':target})
          if spec=='viewall': page.locator('[data-im="view-all"]').first.click(timeout=4000); page.wait_for_timeout(900)
          v=s.view(); snap=s.snap(); pt=point_on_card(s,fx,'c0001',v,snap['vp']); vp=snap['vp']; inside=vp['x']<=pt[0]<=vp['x']+vp['w'] and vp['y']<=pt[1]<=vp['y']+vp['h']
          got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds']}
          page.mouse.dblclick(pt[0],pt[1]); page.wait_for_timeout(900); st=srv.state.state; newids=[x['id'] for x in st['cards'] if x['id'] not in [y['id'] for y in fx['cards']]]
          active=page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,50)})")
          states=page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")
          edited=any(x['id']=='c0001' and x['st']=='editing' for x in states) or (active.get('ce')=='true' and active.get('tag')!='BODY')
          got.update({'count':len(st['cards']),'newIds':newids,'states':states,'editedOriginal':edited,'active':active,'saved':len(srv.state.saved),'savedReasons':[w['body'].get('reason') for w in srv.state.saved],'savedOps':[w['body'].get('reason') for w in srv.state.saved]}); s.shot(out/(a.tag+'-r1-'+spec+'-dblclick.png')); row={'op':'dblclick_text','scale':spec,**got}; rows.append(row); print(a.tag,'dbl',spec,json.dumps({k:got.get(k) for k in ['measuredScale','count','newIds','editedOriginal','saved','savedReasons']},ensure_ascii=False),flush=True)
          # double click reply card
          reset({'x':0,'y':0,'scale':target})
          if spec=='viewall': page.locator('[data-im="view-all"]').first.click(timeout=4000); page.wait_for_timeout(900)
          v=s.view(); snap=s.snap(); pt=point_on_card(s,fx,'c0003',v,snap['vp']); vp=snap['vp']; inside=vp['x']<=pt[0]<=vp['x']+vp['w'] and vp['y']<=pt[1]<=vp['y']+vp['h']
          got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds']}
          page.mouse.dblclick(pt[0],pt[1]); page.wait_for_timeout(900); st=srv.state.state; newids=[x['id'] for x in st['cards'] if x['id'] not in [y['id'] for y in fx['cards']]]
          active=page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,50)})")
          states=page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")
          edited=any(x['id']=='c0003' and x['st']=='editing' for x in states) or active.get('im')=='card-editor'
          got.update({'count':len(st['cards']),'newIds':newids,'states':states,'editedOriginal':edited,'active':active,'saved':len(srv.state.saved),'savedReasons':[w['body'].get('reason') for w in srv.state.saved]}); s.shot(out/(a.tag+'-r1-'+spec+'-dblclick-reply.png')); row={'op':'dblclick_reply','scale':spec,**got}; rows.append(row); print(a.tag,'dbl-reply',spec,json.dumps({k:got.get(k) for k in ['measuredScale','count','newIds','editedOriginal','saved','savedReasons']},ensure_ascii=False),flush=True)
        results['r1']=rows
      if a.mode in ('r2','all'):
        r2={}
        for target in [0,100,350,'mid','bottom']:
          reset({'x':0,'y':0,'scale':1.0}); st0=scroll_top(s); first=settle_scroll(s,0); mx=max(0,(st0 or {}).get('sh',0)-(st0 or {}).get('ch',0)); tgt=(mx//2 if target=='mid' else mx if target=='bottom' else min(target,mx)); sc=settle_scroll(s,tgt); before=scroll_top(s)
          anchor=(32,748); v1=safe_wheel_to_scale(s,0.25,anchor=anchor); page.wait_for_timeout(450); low=scroll_top(s); s.shot(out/(a.tag+'-r2-zoomout-'+str(target)+'.png'))
          v2=safe_wheel_to_scale(s,1.0,anchor=anchor); page.wait_for_timeout(700); after=scroll_top(s); s.shot(out/(a.tag+'-r2-zoomin-'+str(target)+'.png'))
          row={'target':target,'asked':tgt,'before':None if before is None else before['top'],'after':None if after is None else after['top'],'delta':None if (before is None or after is None) else after['top']-before['top'],'lowScale':round(v1['scale'],4),'lowMounted':low is not None,'restoredScale':round(v2['scale'],4),'afterState':None if after is None else after['state'],'saved':len(srv.state.saved)}; r2['zoom_'+str(target)]=row; print(a.tag,'R2 zoom',json.dumps(row,ensure_ascii=False),flush=True)
        # pan out/back
        reset({'x':0,'y':0,'scale':1.0}); st0=scroll_top(s); mx=max(0,st0['sh']-st0['ch']); before=settle_scroll(s,min(350,mx)); b=scroll_top(s)['top']
        page.mouse.move(1200,720); page.mouse.down(); page.wait_for_timeout(50)
        for i in range(1,15): page.mouse.move(1200-1100*i/14, 720); page.wait_for_timeout(22)
        page.mouse.up(); page.wait_for_timeout(450); mid=scroll_top(s); vm=s.view()
        page.mouse.move(100,720); page.mouse.down(); page.wait_for_timeout(50)
        for i in range(1,15): page.mouse.move(100+1100*i/14, 720); page.wait_for_timeout(22)
        page.mouse.up(); page.wait_for_timeout(550); after=scroll_top(s); vb=s.view(); s.shot(out/(a.tag+'-r2-pan-back.png'))
        row={'before':b,'midMounted':mid is not None,'midView':vm,'backView':vb,'after':None if after is None else after['top'],'delta':None if after is None else after['top']-b,'afterState':None if after is None else after['state'],'saved':len(srv.state.saved)}; r2['pan']=row; print(a.tag,'R2 pan',json.dumps(row,ensure_ascii=False),flush=True)
        # cross 30
        reset({'x':0,'y':0,'scale':1.0}); st0=scroll_top(s); mx=max(0,st0['sh']-st0['ch']); before=settle_scroll(s,min(350,mx)); b=scroll_top(s)['top']; anchor=(32,748); trace=[]
        for i in range(30):
          target=0.40 if i%2==0 else 0.60; v=safe_wheel_to_scale(s,target,anchor=anchor); page.wait_for_timeout(100); cur=scroll_top(s); trace.append({'i':i,'scale':round(v['scale'],3),'mounted':cur is not None,'top':None if cur is None else cur['top']})
        v=safe_wheel_to_scale(s,1.0,anchor=anchor); page.wait_for_timeout(600); after=scroll_top(s); s.shot(out/(a.tag+'-r2-cross30-back.png'))
        row={'before':b,'after':None if after is None else after['top'],'delta':None if after is None else after['top']-b,'restoredScale':round(v['scale'],4),'traceFirst':trace[:6],'traceLast':trace[-3:],'unmountedSteps':sum(1 for x in trace if not x['mounted']),'saved':len(srv.state.saved)}; r2['cross30']=row; print(a.tag,'R2 cross30',json.dumps({k:row.get(k) for k in ['before','after','delta','restoredScale','unmountedSteps']},ensure_ascii=False),flush=True)
        # view-all
        wide=copy.deepcopy(fx); wide['cards'].append(card(20,'text','远处置于视图外的卡片，用于把“查看全部”的适配比例压到很低。',x=5200,y=2500,w=260,h=160)); srv.state.state=copy.deepcopy(wide); srv.state.saved.clear(); page.evaluate("([k,v]) => { try{localStorage.setItem('qio-board-view:'+k,v);}catch(e){} }", [BOARD_ID, json.dumps({'x':0,'y':0,'scale':1.0})]); page.reload(wait_until='domcontentloaded', timeout=30000); page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000); page.wait_for_timeout(1000)
        st0=scroll_top(s); mx=max(0,st0['sh']-st0['ch']); before=settle_scroll(s,min(350,mx)); b=scroll_top(s)['top']; page.locator('[data-im="view-all"]').first.click(timeout=4000); page.wait_for_timeout(1200); va=s.view(); low=scroll_top(s); snap=s.snap(); s.shot(out/(a.tag+'-r2-viewall.png'))
        c=next(x for x in wide['cards'] if x['id']=='c0002'); anch=[snap['vp']['x']+c['x']*va['scale']+va['x']+20, snap['vp']['y']+c['y']*va['scale']+va['y']-8]
        v2=safe_wheel_to_scale(s,1.0,anchor=anch); page.wait_for_timeout(700); after=scroll_top(s); s.shot(out/(a.tag+'-r2-viewall-back.png'))
        row={'viewAllScale':round(va['scale'],5),'lowMounted':low is not None,'lowDom':snap['domIds'],'before':b,'after':None if after is None else after['top'],'delta':None if after is None else after['top']-b,'restoredScale':round(v2['scale'],4),'saved':len(srv.state.saved)}; r2['viewall']=row; print(a.tag,'R2 viewall',json.dumps(row,ensure_ascii=False),flush=True); results['r2']=r2
      results['errors']=errs[:10]
      (out/(a.tag+'-r1r2-results.json')).write_text(json.dumps(results,ensure_ascii=False,indent=1,default=str),encoding='utf8')
      browser.close(); srv.__exit__()
    print('DONE',a.tag,a.mode,'rows',len(results.get('r1',[])),'r2',list(results.get('r2',{}).keys()),'errors',len(errs))
if __name__=='__main__': main()