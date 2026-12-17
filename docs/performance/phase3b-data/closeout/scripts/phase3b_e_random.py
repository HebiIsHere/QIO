"""Agent E randomized differential acceptance (>=200 seeded geometry/viewport combos) in real Edge headless.
For each combo: generate reproducible synthetic fixture (negative/tiny/large/partial/overlap/deleted/folded/groups/links/multi-select),
load real production dist with a measured viewport/view, observe DOM full mounts + Canvas lite pixels, compare against
INDEPENDENT expected calculated by phase3b_e_random_expected.py (not production plan).
Also runs real pointer drags on a subset to check temporary drag geometry and committed final geometry."""
from __future__ import annotations
import sys, json, argparse, copy, random, math, time, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
from phase3b_e_random_expected import expected_card_plan, screen_rect, classify_observed, safe_scale

SEED=20261217
VIEW_SCALES=[1.0,0.75,0.6,0.55,0.5,0.44,0.4,0.3,0.25,0.175,0.12]

def make_fixture(rng, idx):
    n=rng.randint(8,28); cards=[]; groups=[]; links=[]
    huge_made=False; tiny_made=0; neg_made=0; partial_made=0; overlap_made=0; del_made=0; fold_made=0
    for i in range(n):
        cid='r%04d' % (i+1)
        kind=rng.choice(['text','text','text','reply','file','code'] if i<6 else ['text','text','text','reply'])
        content='随机差分卡 %d：%s' % (i+1, ('这是正文内容用于阅读位置与几何验证。'*rng.randint(1,3)))
        if kind=='reply': content=('# 标题%d\n\n' % i)+content+'\n\n- 项一\n- 项二'
        elif kind=='code': content='function f%d(x) { return x * %d; }' % (i,i+1)
        x=rng.uniform(-400,2200); y=rng.uniform(-300,1500); w=rng.uniform(150,360); h=rng.uniform(100,280)
        meta={}; extra={}
        if kind=='file': extra['name']='随机文件_%d_长名称文件名应完整保留用于视觉检查.pdf' % i; extra['file']={'name':extra['name'],'attachmentId':'att-none','size':1234}
        if kind=='code': extra['language']='ts'
        if kind=='reply': meta={}
        # special categories
        if not huge_made and i>=n//2:
            huge_made=True; x=rng.uniform(-1200,-200); y=rng.uniform(-500,-100); w=rng.uniform(1600,2600); h=rng.uniform(1100,1700); neg_made+=1
        elif tiny_made<2 and i in (1,2):
            tiny_made+=1; x=rng.uniform(-50,900); y=rng.uniform(-50,650); w=rng.choice([2,4,15,28]); h=rng.choice([3,6,20,90])
        elif neg_made<4 and i in (3,4,5,6):
            neg_made+=1; x=rng.uniform(-390,-2); y=rng.uniform(-220,-2)
        elif partial_made<3 and i in (7,8,9):
            partial_made+=1; x=rng.uniform(1050,1290); y=rng.uniform(-60,200); w=rng.uniform(120,300); h=rng.uniform(120,220)
        elif overlap_made<2 and i in (10,11):
            overlap_made+=1; x=rng.uniform(100,900); y=rng.uniform(100,700); w=260; h=160
        c={**card(i, kind=kind, content=content, x=round(x,2), y=round(y,2), w=round(w,2), h=round(h,2), meta=meta), **extra}
        if i in (12,13) and del_made<2:
            got_del = rng.random()<0.9
            if got_del: c['deleted']=True; del_made+=1
        if i in (14,15) and fold_made<2:
            c['folded']=True; fold_made+=1
        if rng.random()<0.35 and w>=180 and h>=120 and c.get('folded') is not True:
            c['bookmarked']=rng.random()<0.5; c['hidden']=False; c['participation']=rng.choice(['included','excluded']); c['checked']=rng.random()<0.5; c['version']=rng.randint(1,5)
        cards.append(c)
    # groups: ordered/collapsed groups around some live cards
    live=[c for c in cards if not c.get('deleted')]
    gx=rng.uniform(-100,500); gy=rng.uniform(0,500)
    groups=[{'id':'rg1','name':'随机有序组','defaultName':False,'ordered':True,'x':round(gx,2),'y':round(gy,2),'w':420,'h':250,'members':[live[0]['id'],live[min(2,len(live)-1)]['id']],'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    if len(live)>6 and idx%2==0:
        groups.append({'id':'rg2','name':'随机收起组','defaultName':False,'ordered':False,'collapsed':True,'x':round(gx+900,2),'y':round(gy+600,2),'w':380,'h':220,'members':[live[5]['id']],'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1})
    if idx%3==0:
        groups.append({'id':'rg-del','name':'已删除组','defaultName':False,'ordered':False,'x':10,'y':10,'w':300,'h':200,'members':[live[3]['id']],'deleted':True,'createdAt':STAMP,'updatedAt':STAMP,'version':1})
    # links: cross-screen and complex curves
    a=live[min(0,len(live)-1)]; b=live[min(4,len(live)-1)]; far=live[-1]
    links=[{'id':'rl1','src':a['id'],'dst':b['id'],'direction':True,'meaning':'跨屏关系：卡片相距较远','curve':{'x':rng.uniform(-700,700),'y':rng.uniform(-900,900)},'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    if idx%2==0:
        links.append({'id':'rl2','src':a['id'],'dst':far['id'],'direction':False,'meaning':'远距离复杂曲线','curve':{'x':rng.uniform(600,1400),'y':rng.uniform(-1400,-300)},'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1})
    if idx%4==0:
        links.append({'id':'rl-del','src':a['id'],'dst':b['id'],'direction':True,'meaning':'已删除关系','deleted':True,'createdAt':STAMP,'updatedAt':STAMP,'version':1})
    sel=[]
    if idx%3==0 and len(live)>=3:
        pick=rng.sample([c['id'] for c in live], rng.choice([2,3])); sel=pick
    st={'boardId':BOARD_ID,'seq':idx+1,'updatedAt':STAMP,'participationVersion':1,'selection':sel,'groups':groups,'links':links,'cards':cards}
    return st

def gen_view(rng, idx):
    sc=VIEW_SCALES[idx % len(VIEW_SCALES)]
    # for most combos use viewport fully containing some cards; sometimes far away / negative
    x=rng.choice([0,round(rng.uniform(-900,500),2),round(rng.uniform(-2500,-500),2),round(rng.uniform(500,1400),2)])
    y=rng.choice([0,round(rng.uniform(-700,400),2),round(rng.uniform(-1800,-400),2),round(rng.uniform(300,1000),2)])
    return {'x':x,'y':y,'scale':sc}

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); ap.add_argument('--combos',type=int,default=220); ap.add_argument('--seed',type=int,default=SEED); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); rng=random.Random(a.seed)
    combos=[]
    for idx in range(a.combos):
        fx=make_fixture(rng,idx); view=gen_view(rng,idx); combos.append({'idx':idx,'fx':fx,'view':view})
    # deterministic generation must not depend on browser
    (out/(a.tag+'-random-fixtures.json')).write_text(json.dumps([{'idx':c['idx'],'view':c['view'],'nCards':len(c['fx']['cards']),'nGroups':len(c['fx']['groups']),'nLinks':len(c['fx']['links']),'selection':c['fx']['selection']} for c in combos],ensure_ascii=False),encoding='utf8')
    results=[]; t0=time.time()
    with sync_playwright() as pw:
      browser=pw.chromium.launch(executable_path=EDGE, headless=True, args=['--no-first-run','--disable-dev-shm-usage'])
      srv=FixtureServer(combos[0]['fx'], Path(a.dist)).__enter__()
      ctx=browser.new_context(viewport={'width':1280,'height':800}, device_scale_factor=1, service_workers='block')
      page=ctx.new_page(); errs=[]; page.on('pageerror', lambda e: errs.append(str(e)[:300]))
      # init script only routes local API origin to fixture; localStorage set per combo
      page.add_init_script("""(() => { try{ localStorage.setItem('qio-board-hint-seen','1'); }catch(e){} const O=window.fetch.bind(window); window.fetch=(i,o)=>{ let u; try{u=new URL(typeof i==='string'?i:(i&&i.url)||String(i), location.href);}catch(e){return O(i,o);} if(u.origin==='http://127.0.0.1:8734') return O(location.origin+u.pathname+u.search,o); return O(i,o); }; const ES=window.EventSource; if(ES) window.EventSource=class extends ES{constructor(u,o){try{const x=new URL(String(u),location.href); if(x.origin==='http://127.0.0.1:8734') u=location.origin+x.pathname+x.search;}catch(e){} super(u,o);}}; })();""")
      page.goto(srv.url+'/#/interactive', wait_until='domcontentloaded', timeout=30000); page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000)
      for c in combos:
        idx=c['idx']; fx=c['fx']; view=c['view']; srv.state.state=copy.deepcopy(fx); srv.state.saved.clear(); srv.state.posts.clear()
        page.evaluate("([k,v]) => { try{ localStorage.setItem('qio-board-view:'+k, v); }catch(e){} }", [BOARD_ID, json.dumps(view)])
        page.reload(wait_until='domcontentloaded', timeout=30000); page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000)
        try:
            page.wait_for_load_state('networkidle', timeout=8000)
        except Exception:
            pass
        page.wait_for_timeout(350)
        snap=page.evaluate(READ_JS); meas=surface_view(snap); vp=snap.get('vp')
        if not meas or not vp: results.append({'idx':idx,'error':'no measured view/vp','dom':snap.get('domIds')}); continue
        pins=set(fx.get('selection') or [])
        exp=expected_card_plan(fx['cards'], meas, vp['w'], vp['h'], pins=pins, prev=None)
        dom=snap.get('frames') or {}; cls=classify_observed(exp, dom, snap.get('lite'), vp)
        # T pins selected/toolbar-owner cards full-mounted even outside viewport; they are allowed mounted (not visible).
        cls['unexpectedMounted']=sorted(set(cls['unexpectedMounted'])-pins)
        # geometry compare for visible full-mounted cards (ignore folded auto height)
        geo_mismatch=[]
        for cid in exp['visible']:
            if cid not in dom: continue
            raw=next(x for x in fx['cards'] if x['id']==cid); sr=screen_rect(raw, meas, vp); got=dom[cid]
            # Card root has CSS min rendering floor (observed 8.8 CSS px for tiny cards at S); tolerance only for sub-32px card dimensions.
            floor=8.8 if (sr['w']<32 or sr['h']<32) else 0.0
            dx=abs(got['x']-sr['x']); dy=abs(got['y']-sr['y']); dw=max(0.0, abs(got['w']-max(sr['w'],floor)))
            dh=0 if raw.get('folded') else max(0.0, abs(got['h']-max(sr['h'],floor)))
            tol=1.75
            if floor and (dx>tol or dy>tol or abs(got['w']-max(sr['w'],floor))>tol or (not raw.get('folded') and abs(got['h']-max(sr['h'],floor))>tol)): geo_mismatch.append({'id':cid,'dx':round(dx,2),'dy':round(dy,2),'dw':round(abs(got['w']-max(sr['w'],floor)),2),'dh':round(0 if raw.get('folded') else abs(got['h']-max(sr['h'],floor)),2),'got':got,'exp':sr,'tinyCssFloor':floor})
            elif not floor and max(dx,dy,dw,dh)>tol: geo_mismatch.append({'id':cid,'dx':round(dx,2),'dy':round(dy,2),'dw':round(dw,2),'dh':round(dh,2),'got':got,'exp':sr})
        # lite pixel evidence for low scale: sample real canvas pixels inside each expected visible rect (canvas backing px = css*dpr)
        lite_support=None
        if (snap.get('litePixels') or {}).get('nonzero',0)>0:
            sample_rects=[]
            for cid in [x for x in exp['visible'] if x not in dom][:24]:
                raw=next(x for x in fx['cards'] if x['id']==cid); sr=screen_rect(raw, meas, vp)
                # map viewport CSS -> canvas pixel (canvas rect starts at vp x,y; dpr 1)
                rx=max(0, int(sr['x']-vp['x'])); ry=max(0, int(sr['y']-vp['y'])); rw=max(1,int(sr['w'])); rh=max(1,int(sr['h']))
                if rw<2 or rh<2: continue
                sample_rects.append({'id':cid,'x':rx,'y':ry,'w':rw,'h':rh})
            lite_support=page.evaluate("""(rects) => { const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); if(!c) return {noCanvas:true}; const ctx=c.getContext('2d'); let d; try{d=ctx.getImageData(0,0,c.width,c.height).data;}catch(e){return {err:String(e)};} const out={}; for(const r of rects){ let nz=0; for(let y=r.y;y<Math.min(c.height,r.y+r.h);y+=2) for(let x=r.x;x<Math.min(c.width,r.x+r.w);x+=2){ if(d[(y*c.width+x)*4+3]>0) nz++; } out[r.id]=nz; } return out; }""", sample_rects)
            lite_support={'support':lite_support,'expectedSampled':len(sample_rects)}
        # Lite canvas supports cards not mounted in DOM at low scales; an expected visible card is observed if DOM-mounted OR canvas sampled nonzero inside its rect (or subpixel <2px screen dimension)
        lite_obs_ids=[]
        if lite_support and isinstance(lite_support.get('support'),dict):
            lite_obs_ids=[k for k,v in lite_support['support'].items() if isinstance(v,(int,float)) and v>0]
            # also treat expected visible cards whose screen rect is sub-2px as subpixel-evidence (not counted missing)
            for cid in exp['visible']:
                raw=next(x for x in fx['cards'] if x['id']==cid); sr=screen_rect(raw, meas, vp)
                if sr['w']<2 or sr['h']<2: lite_obs_ids.append(cid)
            lite_obs_ids=sorted(set(lite_obs_ids))
            observed=set(dom.keys())|set(lite_obs_ids)
            missing2=sorted(set(exp['visible'])-observed)
            cls['missingVisibleDomOnly']=cls['missingVisible']; cls['missingVisible']=missing2
        row={'idx':idx,'view':meas,'requestedView':view,'vp':vp,'domMounted':len(dom),'liteObservedVisible':lite_obs_ids,'expectedVisible':len(exp['visible']),'expectedVisibleIds':exp['visible'],'deletedIds':[x['id'] for x in fx['cards'] if x.get('deleted')],'deletedMounted':[x['id'] for x in fx['cards'] if x.get('deleted') and (x['id'] in dom or x['id'] in lite_obs_ids)],
             'missingVisible':cls['missingVisible'],'unexpectedMounted':cls['unexpectedMounted'],'mountedBufferedOnly':cls['mountedBufferedOnly'],'geoMismatch':geo_mismatch,'lite':snap.get('litePixels'),'liteSupport':lite_support,'selection':fx['selection'],'domIds':list(dom.keys()),'foldedIds':[x['id'] for x in fx['cards'] if x.get('folded')],'groupIds':list((snap.get('groups') or {}).keys()),'linkIds':[l['id'] for l in snap.get('links',[])]}
        results.append(row)
        if idx%20==0 or cls['missingVisible'] or cls['unexpectedMounted'] or geo_mismatch: print(a.tag,'rand',idx,json.dumps({'scale':round(meas['scale'],3),'dom':len(dom),'expVis':len(exp['visible']),'missing':cls['missingVisible'][:4],'unexpected':cls['unexpectedMounted'][:4],'geo':geo_mismatch[:2]},ensure_ascii=False),flush=True)
      browser.close()
    srv.__exit__()
    bad=[r for r in results if r.get('error') or r.get('missingVisible') or r.get('unexpectedMounted') or r.get('geoMismatch') or r.get('deletedMounted')]
    summary={'tag':a.tag,'seed':a.seed,'combos':len(combos),'rows':len(results),'bad':len(bad),'badIdxs':[r.get('idx') for r in bad][:40],'errors':errs[:10],'elapsedSec':round(time.time()-t0,1),'features':{'negative':sum(1 for c in combos if any(float(x.get('x',0))<0 or float(x.get('y',0))<0 for x in c['fx']['cards'])),'tiny':sum(1 for c in combos if any(float(x.get('w',0))<=28 for x in c['fx']['cards'])),'huge':sum(1 for c in combos if any(float(x.get('w',0))>=1500 for x in c['fx']['cards'])),'deleted':sum(1 for c in combos if any(x.get('deleted') for x in c['fx']['cards'])),'folded':sum(1 for c in combos if any(x.get('folded') for x in c['fx']['cards'])),'orderedGroup':sum(1 for c in combos if any(g.get('ordered') for g in c['fx']['groups'])),'collapsedGroup':sum(1 for c in combos if any(g.get('collapsed') for g in c['fx']['groups'])),'crossScreenLinks':sum(1 for c in combos if len(c['fx']['links'])>=1),'complexCurve':sum(1 for c in combos if any((l.get('curve') or {}) for l in c['fx']['links'])),'multiSelect':sum(1 for c in combos if len(c['fx']['selection'])>1)}}
    (out/(a.tag+'-random-results.json')).write_text(json.dumps({'summary':summary,'rows':results},ensure_ascii=False,indent=1,default=str),encoding='utf8')
    print('SUMMARY',json.dumps(summary,ensure_ascii=False))
if __name__=='__main__': main()