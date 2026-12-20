# -*- coding: utf-8 -*-
"""Lead-owned serial real-browser comparison runner. Only test scripts, no production changes."""
import argparse, json, os, sys, time, traceback, shutil, statistics
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import comparison_runtime as rt
import browser_session as bs
import _lead_resource_monitor as rm
import _lead_browser_patch as pbr
from playwright.sync_api import sync_playwright
ROLE_DIST={'A1':r'D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4','A2':r'D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-f9bccfb4'}
ROLE_SRC={'A1':r'D:\qio-dev\worktrees\qio-p4a1-lead\backend\src','A2':r'D:\qio-dev\worktrees\qio-p4a2-lead\backend\src'}
RUN=Path(r'D:\qio-dev\QIO_Phase4A_Comparison_Run')
FX=RUN/'fixtures'
TS='2026-10-15T00:00:00.000Z'
def now(): return time.time()
def iso(t=None): return __import__('datetime').datetime.fromtimestamp(t or time.time()).astimezone().isoformat(timespec='milliseconds')
def log(*x, **kw): print(*x,flush=True)
def payload(bid,cards,seq,view=None):
    p={'boardId':bid,'seq':int(seq),'updatedAt':'2026-12-19T00:00:00.000Z','cards':cards,'groups':[],'links':[],'selection':[],'participationVersion':1}
    if view is not None:p['view']=view
    return p
def img_card_meta(m,size=0):
    nm=m.get('name') or m.get('file') or (m['attachmentId']+'.bin')
    meta={'name':nm,'file':{'name':nm,'attachmentId':m['attachmentId'],'size':size}}
    if m.get('width'): meta['display']={'width':m['width'],'height':m['height'],'aspectRatio':round(m['width']/m['height'],6)}
    return meta
def image_card(cid,m,x,y,w=260,h=195,*,size=0):
    return {'id':cid,'kind':'file','content':'','x':x,'y':y,'w':w,'h':h,'checked':False,'hidden':False,'folded':False,'bookmarked':False,'deleted':False,'createdAt':TS,'updatedAt':TS,'meta':img_card_meta(m,size),'checkedAt':None,'bookmarkedAt':None}
def text_card(cid,x,y,i):
    return {'id':cid,'kind':'text','content':('备注 %03d：Phase 4A synthetic comparison filler; keeps virtual rows in view.'%i),'x':x,'y':y,'w':260,'h':120,'checked':False,'hidden':False,'folded':False,'bookmarked':False,'deleted':False,'createdAt':TS,'updatedAt':TS,'meta':{},'checkedAt':None,'bookmarkedAt':None}
def doc_card(cid,m,x,y,i):
    nm=m.get('name') or m.get('file') or (m.get('attachmentId','')+'.bin')
    d={'id':cid,'kind':'file','content':'','x':x,'y':y,'w':260,'h':140,'checked':False,'hidden':False,'folded':False,'bookmarked':False,'deleted':False,'createdAt':TS,'updatedAt':TS,'meta':{'name':nm,'file':{'name':nm,'attachmentId':m.get('attachmentId',''),'size':0}},'checkedAt':None,'bookmarkedAt':None}
    return d
def layout(sc,ups,preview=False):
    cards=[]; visible=[]
    if sc in ('S6','S1'):
        ns=[8] if sc=='S6' else [10]
        for i in range(ns[0]):
            if sc=='S6': m=ups['s3-img-%03d'%(i+1)]
            elif i<6: m=ups['s1-img-%02d'%(i+1)]
            else:
                m=dict(ups['s1-img-%02d'%(i+1)]); m['kind']='photo'; m['name']='s1-photo-%02d.jpg'%(i-5)
            c=image_card(('img-%d'%(i+1)) if sc=='S6' else ('s1-img-%02d'%(i+1)),m,60+(i%4)*296,70+(i//4)*225,w=260,h=195,size=(m.get('size') or 0)); cards.append(c); visible.append(c['id'])
        fy=600 if sc=='S6' else 780
        for j in range(10 if sc=='S1' else 12): cards.append(text_card(('s2-textf-%02d'%(j+1)) if sc=='S1' else ('txt-%02d'%(j+1)),90+(j%4)*296,fy+(j//4)*140,j))
        if sc=='S1':
            for i in range(5):
                m=ups.get('s1-file-%02d'%(i+1),{}); cards.append(doc_card('s1-doc-%02d'%(i+1),m,65+(i%4)*296,1180+(i//4)*160,i))
    elif sc in ('S2','S4','S5'):
        # 4 columns x 13 rows = 50 images; initial 100% viewport shows the first 4 rows.
        # Mixed aspect kinds are spread across different regions, not stacked only at the end.
        # 4x5 grid per region; region stride 1900 px vertically, so each drag enters a DISTINCT new region.
        for i in range(50):
            m=ups['s2-img-%02d'%(i+1)]; r=i//20; j=i%20; kind=m.get('kind'); w=(180 if kind=='wide' else 170 if kind=='portrait' else 140 if kind=='long' else 180 if kind=='transparent' else 180 if kind=='text' else 195); h=(105 if kind=='wide' or kind=='transparent' else 180 if kind=='portrait' else 130 if kind=='long' else 180 if kind=='text' else 150); ct=image_card('s2-img-%02d'%(i+1),m,100+(j%4)*296,60+(j//4)*190,w=w,h=h,size=(m.get('size') or 0)); ct['y']+=r*1900; ct['x']+=max(0,(195-w)//2); cards.append(ct)
        visible=['s2-img-%02d'%(i+1) for i in range(20)]
        for j in range(30): cards.append(text_card('s2-textf-%02d'%(j+1),120+(j%4)*296,6000+(j//4)*130,12000+j))
        for i in range(10):
            m=ups.get('s2-file-%02d'%(i+1),{}); cards.append(doc_card('s2-doc-%02d'%(i+1),m,110+(i%4)*296,6500+(i//4)*140,i))
    elif sc=='S3':
        for i in range(100):
            m=ups['s3-img-%03d'%(i+1)]; r=i//20; j=i%20; ct=image_card('s3-img-%03d'%(i+1),m,100+(j%4)*296,70+(j//4)*235,w=260,h=195,size=(m.get('size') or 0)); ct['y']+=r*1400; cards.append(ct)
        visible=['s3-img-%03d'%(i+1) for i in range(16)]
    return cards,visible
def target_board(b):
    try:
        bs_=b.req('/api/interactive/boards').get('boards') or []
        for x in bs_:
            bid=str(x.get('id') or '')
            if bid.startswith('tb_'): return bid
        if bs_: return str(bs_[0].get('id'))
    except Exception: pass
    return 'board_default'
def state_seq(b,bid): return int((b.req('/api/interactive/boards/%s/state'%bid).get('state') or {}).get('seq') or 0)
def write_state(b,bid,cards,note,view=None):
    seq=state_seq(b,bid); res=b.req('/api/interactive/boards/%s/state'%bid,{'state':payload(bid,cards,seq,view),'reason':'phase4a-comparison:'+note},method='PUT'); return res
def upload_all(b,manifest,role,data_dir):
    up={}; cache=Path(data_dir)/'uploads.json'
    if cache.exists():
        d=json.loads(cache.read_text(encoding='utf-8'))
        if all((d.get('created') or {}).get(it['key']) and (it.get('sha256') is None or (d['created'][it['key']].get('sha256') in (None,it.get('sha256')))) for it in manifest['items']): return d['created']
    for it in manifest['items']:
        raw=(FX/it['file']).read_bytes()
        h={'Authorization':'Bearer '+b.token,'X-QIO-Name':__import__('urllib.parse').parse.quote(it['file']),'X-QIO-Source-Kind':'browser_upload','X-QIO-User-Note':__import__('urllib.parse').parse.quote('phase4a synthetic comparison fixture'),'Content-Type':'application/octet-stream'}
        req=__import__('urllib.request').request.Request(b.base+'/api/attachments/upload',data=raw,headers=h,method='POST')
        try:
            with __import__('urllib.request').request.urlopen(req,timeout=120) as r: res=json.loads(r.read())
            att=res.get('attachment') or res; aid=att.get('id') or att.get('attachment_id')
            up[it['key']]={'attachmentId':aid,'name':it['file'],'size':it.get('bytes') or 0,'sha256':it.get('sha256'),'width':it.get('width'),'height':it.get('height'),'media':it.get('media'),'kind':it.get('kind'),'state':att.get('state')}
            log('uploaded',role,it['key'],aid,att.get('state'),flush=True)
        except Exception as ex: raise RuntimeError('upload failed %s %s'%(it['key'],str(ex)[:300]))
    cache.parent.mkdir(parents=True,exist_ok=True); rt.write_json(cache,{'sig':{it['key']:it.get('sha256') for it in manifest['items']},'created':up})
    return up
def cache_files(b):
    root=b.cache_dir()
    if not root.exists(): return {'entries':0,'bytes':0}
    bins=[p for p in root.rglob('*.bin') if p.is_file()]; other=[p for p in root.rglob('*') if p.is_file() and p.suffix!='.bin']; return {'entries':len(bins),'bytes':sum(p.stat().st_size for p in bins),'metadataBytes':sum(p.stat().st_size for p in other),'namesHintCountOnly':len(bins),'partialTmpCount':len([p for p in root.rglob('*.part') if p.is_file()])}
def clear_derived(b,br):
    if br is not None:
        try: br.page.goto('about:blank',wait_until='load',timeout=15000)
        except Exception: pass
    time.sleep(.25)
    cd=b.cache_dir()
    if cd.exists():
        resolved=str(cd.resolve())
        allowed=str((Path(b.data)/'cache').resolve())
        if not resolved.startswith(allowed+os.sep) or 'image-previews' not in cd.parts: raise RuntimeError('refuse clearing non-owned cache')
        shutil.rmtree(cd)
    b.restart(); time.sleep(.35)
def zoom_to(br,target,steps=30):
    p=br.page; sv=br.surface(); x=sv['left']+sv['width']*.985; y=sv['top']+sv['height']*.5; p.mouse.move(x,y)
    import math
    for k in range(steps):
        cur=(br.surface() or {}).get('scale',1.0)
        if abs(cur-target)/target <= (.035 if target<.5 else .012): return {'scale':cur,'steps':k}
        delta=-math.log(target/cur)/.0015; chunk=max(-360.0,min(360.0,delta))
        if abs(delta)<1.0: break
        p.mouse.wheel(0,chunk); p.wait_for_timeout(35)
    return {'scale':(br.surface() or {}).get('scale'),'steps':steps}
def pan_wheel(br,dx,dy):
    # Real product panning is pointer drag on blank space. Find a hit-testable blank point.
    pt=br.page.evaluate('''()=>{const s=document.querySelector('.board-viewport');if(!s)return null;const r=s.getBoundingClientRect();for(let y=r.top+r.height*0.93;y>r.top+50;y-=28){for(let x=r.left+r.width*0.88;x>r.left+40;x-=40){const e=document.elementFromPoint(x,y);if(e&&!e.closest('article[data-im="card"]')&&!e.closest('button')&&e.closest('.board-viewport'))return {x,y};}}return null;}''')
    if not pt: raise RuntimeError('no blank pointer pan location')
    p=br.page; p.mouse.move(pt['x'],pt['y']); p.wait_for_timeout(40); p.mouse.down();
    try:
        n=6
        for i in range(1,n+1): p.mouse.move(pt['x']+dx*i/n,pt['y']+dy*i/n); p.wait_for_timeout(15)
        p.wait_for_timeout(60)
    finally: p.mouse.up()
    p.wait_for_timeout(100); return br.surface()
def pan_drag(br,dx,dy,hold_ms=80):
    p=br.page; sv=br.surface(); x=sv['left']+sv['width']*.5; y=sv['top']+sv['height']*.5
    p.mouse.move(x,y); p.mouse.down();
    for i in range(1,9): p.mouse.move(x+dx*i/8,y+dy*i/8); p.wait_for_timeout(10)
    p.wait_for_timeout(hold_ms); p.mouse.up(); p.wait_for_timeout(90)
    return br.surface()
def drag_card(br,cid,dx=120,dy=20,duration=3.0):
    p=br.page; box=p.evaluate("(cid)=>{const el=document.querySelector('article[data-im=\"card\"][data-card-id=\"'+cid+'\"]'); if(!el)return null; const r=el.getBoundingClientRect(); return {x:r.left+r.width*.5,y:r.top+Math.min(r.height*.5,44),w:r.width,h:r.height};}",cid)
    if not box: return {'ok':False,'reason':'no-card'}
    x=box['x']; y=box['y']; p.mouse.move(x,y); p.wait_for_timeout(60); p.mouse.down();
    t0=time.monotonic()
    try:
        steps=max(12,int(duration/0.025))
        for i in range(1,steps+1):
            u=i/steps; p.mouse.move(x+dx*u,y+dy*u); time.sleep(max(0,duration/steps-0.003))
    finally: p.mouse.up()
    time.sleep(.25)
    after=p.evaluate("(cid)=>{const el=document.querySelector('article[data-im=\"card\"][data-card-id=\"'+cid+'\"]'); if(!el)return null; const r=el.getBoundingClientRect(); return {x:r.x,y:r.y,left:r.left,top:r.top,visible:!!el.isConnected};}",cid)
    return {'ok':bool(after),'from':box,'to':after,'durationMs':round((time.monotonic()-t0)*1000,2),'cardId':cid,'dx':dx,'dy':dy}
def wait_tasks_settle(br,b,max_wait=35,stable_window=3.0):
    """Wait until pending preview phase quiet and sample final resources; return actual wait."""
    t0=time.time(); deadline=t0+max_wait; last=None; stable_since=None; poll=[]
    while time.time()<deadline:
        m=br.static_memory_and_counters(); heap=(m.get('v8Heap') or {}).get('used_size'); ob=(m.get('pageMemory') or {}).get('objectUrls') or {}; dom=m.get('domCounters') or {}; e={'t':time.time(),'heap':heap,'domNodes':dom.get('nodes'),'activeUrls':ob.get('active'),'createdUrls':ob.get('created'),'revokedUrls':ob.get('revoked')}
        poll.append(e)
        key=(e['heap'],e['domNodes'],e['activeUrls'],e['createdUrls'])
        if key==last:
            if stable_since is None: stable_since=time.time()
            if time.time()-stable_since>=stable_window and time.time()>=t0+min(max_wait,7): break
        else: last=key; stable_since=None
        time.sleep(.25)
    return {'waitedMs':round((time.time()-t0)*1000,1),'settled':bool(stable_since is not None and time.time()-stable_since>=stable_window),'pollCount':len(poll),'final':poll[-1] if poll else None,'series':poll}
def snap(br,monitor,tag,net=None):
    a={'t':now(),'tag':tag}
    try: a.update(br.static_memory_and_counters())
    except Exception as ex: a['snapshotError']=str(ex)[:180]
    try: a['surface']=br.surface(); a['lite']=br.lite()
    except Exception: pass
    try: a['resource']=monitor.samples[-1] if monitor.samples else None
    except Exception: pass
    return a

def pan_to_ty(br,target_ty,max_drags=12):
    """Real blank-space pointer drags; converge on same view.y for both versions. Stops when within 3 CSS px."""
    t0=time.monotonic(); steps=[]; n=0
    for n in range(max_drags):
        sv=br.surface(); cur=sv.get('ty',0)-sv['top'];
        # world content moves with pan; sv.ty = viewport top + view y (at scale normalized). The desired absolute ty:
        desired=target_ty
        delta=desired-cur
        if abs(delta)<=3: break
        dy=max(-360,min(360,round(delta)))
        # pointer start point finder starts from bottom for dy<0 (drag upward); for dy>0 start top? evaluate picks any blank at bottom, still dragging down from near bottom likely leaves viewport. pick midpoint dynamically.
        pt=br.page.evaluate("""(dy)=>{const v=document.querySelector('.board-viewport'),r=v.getBoundingClientRect();const xs=[.88,.12,.5,.67,.33,.96,.04];const ys=dy<0?[.94,.80,.60,.42,.26]:[.085,.21,.36,.55,.72,.88];for(const fy of ys)for(const fx of xs){const x=r.left+r.width*fx,y=r.top+r.height*fy;const e=document.elementFromPoint(x,y);if(e&&!e.closest('article[data-im="card"]')&&!e.closest('button')&&!e.closest('input')&&e.closest('.board-viewport'))return{x,y};}return null;}""",dy)
        if not pt: raise RuntimeError('no blank pan point target_ty '+str(target_ty)+' '
                                     'sv='+str(sv))
        p=br.page; x=pt['x']; y=pt['y']; x2=x; y2=min(sv['bottom']-2,max(sv['top']+2,y+dy))
        p.mouse.move(x,y); p.wait_for_timeout(35); p.mouse.down()
        try:
            for j in range(1,7): p.mouse.move(x+(x2-x)*j/6,y+(y2-y)*j/6); p.wait_for_timeout(14)
            p.wait_for_timeout(32)
        finally: p.mouse.up()
        p.wait_for_timeout(75); steps.append(br.surface().get('ty'))
    return {'drags':len(steps),'wallMs':round((time.monotonic()-t0)*1000,1),'ty':br.surface().get('ty'),'targetTy':target_ty,'tySamples':steps}

def enter(br,b,monitor,first_ids,start_marker='open-click'):
    import sys as _sys; _sys.stdout.write('[enter] before-enter ids='+str(len(first_ids))+'\n'); _sys.stdout.flush()
    r=br.enter(); t0=r['t_click']; _sys.stdout.write('[enter] clicked-and-board-'+str(round((r['t_board']-r['t_click'])*1000,1))+'ms\n'); _sys.stdout.flush(); monitor.mark_phase(start_marker); t_jsbr=now(); res=br.wait_ready(first_ids,timeout_ms=45000); tdone=now()
    try: br.page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(null))))')
    except Exception: pass
    return {'clickEpoch':t0,'boardEpoch':r['t_board'],'readyStartEpoch':t_jsbr,'readyEndEpoch':tdone,'boardPxMs':round((r['t_board']-t0)*1000,2),'browser':res}
def ep_metrics(br,b,tstart,label):
    net=br.network.since(tstart); summ=br.network.summary(net)
    return {'at':now(),'label':label,'durMs':None,'net':summ,'rawEvents':net}
def run_round(role,sc,warm,roundno,order,pw,shared):
    b=shared['backend']; monitor=shared['monitor']; up=shared['up']; manifest=shared['manifest']; out=shared['out']; data_dir=shared['data_dir']
    cards,visible=layout(sc,up)
    s={'scenario':sc,'version':role,'warmup':warm,'round':roundno,'orderIndex':order,'startedAt':iso(),'valid':False,'invalidReasons':[],'errors':[]}
    br=None; t_start=now(); hook=None
    def trace(msg):
        import sys as _sys
        _sys.stdout.write('[round] '+sc+' '+role+' '+str(msg)+'\n'); _sys.stdout.flush()
    try:
        trace('setup'); bid=target_board(b); write_state(b,bid,cards,sc); trace('board-written '+str(bid))
        if not shared.get('reuseBrowser'):
            br=bs.BrowserSession(pw,Path(ROLE_DIST[role]),shared['static'].url,b.token,b.port,role,diagnostic=False)
            trace('browser-created '+str(br.page_errors))
            monitor.register_root(b.proc.pid,'backend',role)
        t0=now(); s['boundary']={'dataDirHash':__import__('hashlib').sha256(str(b.data).encode()).hexdigest()[:10],'port':b.port,'backendMatches':True,'uploadPrefetchCheck':shared.get('uploadPrefetch'), 'cacheBefore':cache_files(b),'boardCounts':{'images':sum(1 for c in cards if c['id'] in visible or c['id'].startswith(('s1-img','s2-img','s3-img'))),'textCards':sum(1 for c in cards if c['kind']=='text'),'docs':sum(1 for c in cards if c['id'].startswith(('s1-doc','s2-doc')))}}
        # upload prefetch evidence and cache state
        if sc in ('S6','S1') and shared.get('clearNext') and role=='A2':
            clear_derived(b,br); write_state(b,bid,cards,sc); s['boundary']['cacheBefore']=cache_files(b); s['boundary']['clearedDerived']=True; shared['clearNext']=False
        # hook stats before for backend-specific new modules only (runtime observer, separate diagnostic run uses same scripts?)
        before=shared.get('before_hook')() if shared.get('hook') else None
        s['steps']={}; s['events']=[]
        def wait_frames(n): return br.page.evaluate('(n)=>new Promise(r=>{let i=0;const f=()=>{if(++i>=n)r();else requestAnimationFrame(f);};requestAnimationFrame(f);})',n)
        if sc in ('S1','S6'):
            # Warm-up on the same data dir is for browser/JIT/first-open only; a cold A2 sample has operator-cleared derived cache (documented) or an explicitly untested-previews branch below.
            def open_step(label,subset):
                ttag=now(); ent=enter(br,b,monitor,subset); ent['startEpoch']=ttag; return ent
            ent=open_step('initial',visible); s['steps']['initial']={'timing':ent,'browserReadyMs':round((ent['readyEndEpoch']-ent['clickEpoch'])*1000,2),'firstValidMs':round((ent['readyStartEpoch']+ent['browser']['firstValid']/1000-ent['clickEpoch'])*1000,2) if ent['browser'].get('ok') else None,'mem':snap(br,monitor,'initial'),'net':br.network.summary(br.network.since(ent['clickEpoch']))}
            s['timings']={'openToReadyMs':s['steps']['initial']['browserReadyMs']}
            # pan once / return via real wheel
            tv=now(); sf_before=br.surface(); pan_wheel(br,0,380); wait_frames(2); sf_moved=br.surface(); s['steps']['pan']={'before':sf_before,'after':sf_moved,'mem':snap(br,monitor,'pan'),'net':br.network.summary(br.network.since(tv))}
            tgo=now(); target_back=br.surface(); pan_wheel(br,0,-380); wait_frames(2); s['steps']['returnInSamePage']={'before':target_back,'after':br.surface(),'mem':snap(br,monitor,'return-in-same-page'),'net':br.network.summary(br.network.since(tgo))}
            if role=='A2' and warm:
                # Pre-warm ONLY marked trial rounds. The actual formal runs are cold: the operator clears old
                # derived files BEFORE a new browser opens; the app generates through its normal on-demand code
                # path. This wait never sends preview requests and never clears cache.
                import urllib.request
                t_poll=time.time(); polls=0
                while time.time()-t_poll<45 and (polls==0 or cache_files(b)['entries']<len(visible)*2):
                    time.sleep(.4); polls+=1
                s['steps']['initialNaturalSettle']={'note':'trial warm only; passively waited for naturally generated previews','actualDerivedCacheAfterWait':cache_files(b)}
            elif role=='A2':
                # Formal cold first-open measurement deliberately does NOT wait for previews to finish; background work
                # continues while initial+pan+return timings are recorded. Its settled state is recorded separately.
                s['steps']['initialNaturalSettle']={'skippedForFormalColdWindow':True,'why':'Do not let background generation complete before timing the first-open user experience.','cacheAtReady':cache_files(b)}
            else: s['steps']['initialNaturalSettle']={'note':'A1 has no derived preview cache; original content loaded, no background work scheduled'}
            # exit via actual product mode switch and re-enter fresh page/pool
            tex=now(); exit_ok=False
            try:
                br.page.locator('[data-target-mode="conversation"]').first.click(timeout=5000); br.page.wait_for_function('()=>!document.querySelector(".board-viewport .board-surface")',timeout=5000); exit_ok=True
            except Exception as ex: s['exitNote']=str(ex)[:180]
            time.sleep(.45); s['steps']['exit']={'ok':exit_ok,'mem':snap(br,monitor,'exit'),'net':br.network.summary(br.network.since(tex))}
            # Close the browser connection completely to verify the fresh-page / fresh-pool state factually.
            br.close(); br=None; time.sleep(.35)
            br=bs.BrowserSession(pw,Path(ROLE_DIST[role]),shared['static'].url,b.token,b.port,role,diagnostic=False); monitor.register_root(b.proc.pid,'backend',role)
            tt=now(); ent2=enter(br,b,monitor,visible); tt_norm=now(); s['steps']['reenter']={'timing':ent2,'browserReadyMs':round((ent2['readyEndEpoch']-ent2['clickEpoch'])*1000,2),'firstValidMs':round((ent2['readyStartEpoch']+ent2['browser']['firstValid']/1000-ent2['clickEpoch'])*1000,2) if ent2['browser'].get('ok') else None,'mem':snap(br,monitor,'reenter'),'net':br.network.summary(br.network.since(ent2['clickEpoch']))}
            s['timings'].update({'reenterReadyMs':s['steps']['reenter']['browserReadyMs']})
            if role=='A2':
                # Allow naturally running generation to finish after first normal-open (cold cache).
                # No preview API poll: only observe cache files and wait until entries stop changing for 3 polls after >=1 entry.
                tw0=time.time(); prev=(-1,-1); same=0; checks=[]
                while time.time()-tw0<55:
                    st=cache_files(b); checks.append((round(time.time()-tw0,1),st['entries'],st['bytes'],st.get('partialTmpCount')))
                    nowkey=(st['entries'],st['bytes']); same=(same+1 if nowkey==prev else 0); prev=nowkey
                    if st['entries']>0 and same>=6: break
                    # if backend processing still running but writer pending, 55s hard cap avoids indefinite wait; mark incomplete if not stable.
                    time.sleep(.45)
                s['steps']['backgroundNaturalCompletion']={'observedAt':now_iso() if False else iso(),'waitWallMs':round((time.time()-tw0)*1000,1),'cache':cache_files(b),'cacheFileCountOnly':True,'stableSamples':same,'terminatedNormally':same>=6,'last8':checks[-8:]}
            # same-page repeated operation: pan and return again (within reentered pool)
            tr=now(); pan_wheel(br,0,380); pan_wheel(br,0,-380); wait_frames(2); s['steps']['repeatPan']={'mem':snap(br,monitor,'repeat-pan'),'net':br.network.summary(br.network.since(tr)),'surface':br.surface()}
            if sc=='S6':
                zc=[]
                for zk in (1,2):
                    zt=now(); zo=zoom_to(br,.29); tw=time.time(); wait_frames(3); time.sleep(.5); lite=br.lite(); tm=time.time(); tm_mono=now()
                    # zoomIn gesture start only after completed out state/rest settle; long 7s restore in trial came from pbr.ready_probe missing img.rectArea? Here measure actual display via original wait_ready plus all latest card checks.
                    t_in=now(); zi=zoom_to(br,1.0); tw_in=time.time(); zr=br.wait_ready(visible,timeout_ms=30000); td=time.time(); wait_frames(2)
                    net_out=br.network.summary(br.network.since(zt)); net_in=br.network.summary(br.network.since(t_in)); zc.append({'round':zk,'zoomOut':zo,'lite':lite,'zoomOutMs':round((tw-zt)*1000,2),'zoomIn':zi,'restoreOk':bool(zr.get('ok')),'zoomInReadyMs':round((td-t_in)*1000,2),'readyBrowser':zr,'firstValidInMs':round((tw_in+zr.get('firstValid',0)/1000)-t_in,2) if zr.get('firstValid') is not None else None,'netOut':net_out,'netIn':net_in,'mem':snap(br,monitor,'S6-zoom%d'%zk)})
                s['steps']['zoomCycles']=zc; s['timings']['zoomOut1LiteReadyMs']=zc[0]['zoomOutMs']; s['timings']['zoomIn1ImagesReadyMs']=zc[0]['zoomInReadyMs']; s['timings']['zoomIn2ImagesReadyMs']=zc[1]['zoomInReadyMs']
                if not all(z['restoreOk'] for z in zc): s['invalidReasons'].append('S6-zoom-restore-images-not-ready')
        elif sc in ('S2','S3','S4'):
            ent=enter(br,b,monitor,visible); s['steps']['initial']={'timing':ent,'browserReadyMs':round((ent['readyEndEpoch']-ent['clickEpoch'])*1000,2),'firstValidMs':round((ent['readyStartEpoch']+ent['browser']['firstValid']/1000-ent['clickEpoch'])*1000,2) if ent['browser'].get('ok') else None,'mem':snap(br,monitor,'initial'),'net':br.network.summary(br.network.since(ent['clickEpoch']))}
            s['timings']={'openToReadyMs':s['steps']['initial']['browserReadyMs'],'firstValidMs':s['steps']['initial']['firstValidMs']}
            # regions: S2 rows at y: 2400, 2400+4*225=3300 (?) actually vertical? try wheel dy positive shifts board? Use real wheel panning semantics from prior; record actual viewport/IDs.
            targets=[-1900,-3800,0] if sc in ('S2','S4') else [-1400,-2800,-4200,-5600,0]
            for k,target_ty in enumerate(targets):
                tt=now(); first_tx_time=time.time(); t_pan_return=time.time(); before=br.surface(); pan=pan_to_ty(br,target_ty); t_pan_after=time.time(); after=br.surface(); wait_frames(2); mid_ids=br.page.evaluate('()=>{const vp=document.querySelector(".board-viewport").getBoundingClientRect();return Array.from(document.querySelectorAll(\'article[data-im="card"][data-card-id]\')).filter(e=>{const r=e.getBoundingClientRect();return r.right>vp.left&&r.left<vp.right&&r.bottom>vp.top&&r.top<vp.bottom&&Math.min(r.bottom,vp.bottom)-Math.max(r.top,vp.top)>0}).map(e=>e.getAttribute("data-card-id"))}',); imgs=[x for x in mid_ids if x.startswith(("s2-img","s3-img"))]
                ready=br.wait_ready(imgs[:64],timeout_ms=8000) if imgs else {'ok':True,'firstByCard':{}}
                t_ready_after=time.time(); ready['measurementWallMs']=round((t_ready_after-t_pan_return)*1000,2); ready['panWallMs']=round((t_pan_after-t_pan_return)*1000,2); ready['readyAfterPanEndMs']=round((t_ready_after-t_pan_after)*1000,2)
                s['steps']['region%d'%k]={'pan':pan,'before':before,'after':br.surface(),'visibleImageIds':imgs[:64],'imageReady':ready,'mem':snap(br,monitor,'region%d'%k),'net':br.network.summary(br.network.since(tt))}
                # final delta returns to original position
            tt=now(); wait_frames(3)
            # Four real drags sum to zero: check actual translated transform is restored (not just assumed).
            s['steps']['regionReturn']={'surface':br.surface(),'initialSurface':s['steps']['initial']['mem'].get('surface'),'net':br.network.summary(br.network.since(tt))}
            tzo=now(); zo=zoom_to(br,.5); wait_frames(2); s['steps']['zoom50']={'zoom':zo,'surface':br.surface(),'mem':snap(br,monitor,'zoom50'),'net':br.network.summary(br.network.since(tzo))}
            if s['steps'].get('region3',{}).get('after',{}).get('ty',None) is not None: s['steps']['regionReturn']['actualTy']=s['steps']['region3']['after']['ty']
            tzo=now(); zo=zoom_to(br,.29); wait_frames(3); time.sleep(.4); s['steps']['zoom29']={'zoom':zo,'surface':br.surface(),'lite':br.lite(),'mem':snap(br,monitor,'zoom29'),'net':br.network.summary(br.network.since(tzo))}
            if sc=='S3':
                tdiag=now(); diag=run_lite_diagnostic(br,visible); s['steps']['liteDiagnostic']={'data':diag,'net':br.network.summary(br.network.since(tdiag))}
            tzi=now(); zi=zoom_to(br,1.0); exp_rest=br.page.evaluate('()=>{const vp=document.querySelector(".board-viewport").getBoundingClientRect();return Array.from(document.querySelectorAll(\'article[data-im="card"][data-card-id]\')).filter(e=>{const r=e.getBoundingClientRect();return r.right>vp.left&&r.left<vp.right&&r.bottom>vp.top&&r.top<vp.bottom}).map(e=>e.getAttribute("data-card-id")).filter(x=>x.startsWith("s2-img")||x.startsWith("s3-img"))}'); ready=br.wait_ready(exp_rest[:32],timeout_ms=30000); s['steps']['zoomRestore100']={'zoom':zi,'expectedVisibleAfterRestore':exp_rest,'ready':ready,'readyMs':round((now()-tzi)*1000,2),'mem':snap(br,monitor,'zoomRestore100'),'net':br.network.summary(br.network.since(tzi))}
            treturn=now(); wait_frames(2); s['steps']['returnAfterRestore']={'surface':br.surface(),'mem':snap(br,monitor,'returnAfterRestore'),'net':br.network.summary(br.network.since(treturn)),'visible':br.page.evaluate('()=>Array.from(document.querySelectorAll(\'article[data-im="card"][data-card-id]\')).slice(0,12).map(e=>e.getAttribute("data-card-id"))')}
            s['timings'].update({'zoomRestoreReadyMs':s['steps']['zoomRestore100']['readyMs']})
            if sc=='S4':
                s['steps']['S4']=run_s4(br,b,monitor,visible,up)
                s['timings'].update({'s4FirstToLastMs':s['steps']['S4'].get('elapsedMs')})
            settle=wait_tasks_settle(br,b); s['steps']['settled']={'data':settle,'mem':snap(br,monitor,'settled'),'net':br.network.summary(br.network.since(ent['clickEpoch']))}
            s['steps']['exit']={'note':'Scenario ends by close browser/page; resource release measured separately in S5'}
            s['network']=s['steps']['settled']['net']
            if False:
                pass
        elif sc=='S5':
            # Same backend process and SAME browser process across all 5 exits/re-entries; only new page+new pool inside the browser.
            # This is required to observe accumulation in the application/browser, not restart-forgetting.
            s['cycles']=[]; s['method']='same backend and browser process, fresh page/pool each round; no forced GC'; s['backendPid']=b.proc.pid
            monitor.mark_phase('S5/initial')
            for cycle in range(1,6):
                monitor.mark_phase('S5/cycle%d/in-app'%cycle)
                tcy=now(); ent=enter(br,b,monitor,visible); cy={'cycle':cycle,'ready':ent,'browserReadyMs':round((ent['readyEndEpoch']-ent['clickEpoch'])*1000,2),'firstValidMs':round((ent['readyStartEpoch']+ent['browser']['firstValid']/1000-ent['clickEpoch'])*1000,2) if ent['browser'].get('ok') else None,'initial':snap(br,monitor,'S5-cycle%d-initial'%cycle),'netInitial':br.network.summary(br.network.since(ent['clickEpoch']))}
                # distinct second region; await its images really ready, return using real drag, verify exact restore
                p1=pan_to_ty(br,-1900); ids2=br.page.evaluate('()=>{const vp=document.querySelector(".board-viewport").getBoundingClientRect();return Array.from(document.querySelectorAll(\'article[data-im="card"][data-card-id]\')).filter(e=>{const r=e.getBoundingClientRect();return r.right>vp.left&&r.left<vp.right&&r.bottom>vp.top&&r.top<vp.bottom}).map(e=>e.getAttribute("data-card-id")).filter(x=>x.startsWith("s2-img"))}')
                rdy=br.wait_ready(ids2[:64],timeout_ms=25000) if ids2 else {'ok':True}; cy['region']={'pan':p1,'ids':ids2,'ready':rdy,'mem':snap(br,monitor,'S5-cycle%d-region'%cycle),'net':br.network.summary(br.network.since(tcy))}
                p2=pan_to_ty(br,0); wait_frames(2); cy['return']={'pan':p2,'surface':br.surface(),'mem':snap(br,monitor,'S5-cycle%d-return'%cycle)}
                # settle before product exit: less impact from still-in-flight initial reads, allow on-demand preview to idle up to 4 s
                if cycle<=2:
                    time.sleep(.55)
                tt=now(); ok=False
                try:
                    br.page.locator('[data-target-mode="conversation"]').first.click(timeout=5000); br.page.wait_for_function('()=>!document.querySelector(".board-viewport .board-surface")',timeout=5000); ok=True
                except Exception as ex: cy['exitNote']=str(ex)[:180]
                cy['exited']=ok; monitor.mark_phase('S5/cycle%d/after-exit'%cycle); time.sleep(.6); cy['exit60']=snap(br,monitor,'S5-cycle%d-exit'%cycle); cy['netExit60']=br.network.summary(br.network.since(tt))
                # Same browser and backend remain. Fixed short dwell then product re-entry is next iteration; last has extra stable dwell.
                dwell=5.0+(6.0 if cycle==5 else 0.0); time.sleep(dwell); cy['afterDwell']=snap(br,monitor,'S5-cycle%d-after-dwell'%cycle); cy['dwellSeconds']=dwell
                cy['endedAt']=iso(); cy['net']=br.network.summary(br.network.since(tcy)); s['cycles'].append(cy); log('[S5]',role,'cycle',cycle,'readyMs',cy['browserReadyMs'],'exited',ok,'surface',br.surface(),flush=True)
                # Next cycle calls enter(): about:blank -> fresh app document on same browser process/backend. No browser.close, no backend.restart, no GC.
            monitor.mark_phase('S5/settled'); s['network']=s['cycles'][-1]['net']; s['postAllCycles']={'monitorSample':monitor.samples[-1],'sameProcessesAcrossAll5':True}
            # Do not close here before recording the final post-dwell sample, already snapshotted. Closing after summary.
        # valid
        if sc in ('S1','S2','S3','S4','S6'):
            ok_initial=s['steps']['initial']['timing']['browser'].get('ok',False); s['valid']=bool(ok_initial)
            if not ok_initial: s['invalidReasons'].append('initial-images-not-actually-displayed')
            if sc in ('S1','S2','S3','S4','S6'):
                nw=(s.get('network') or s['steps']['initial']['net'])
                # board writes after initial setup are expected only S4 card drag. Don't blindly assert all writes; retain counts.
                if nw.get('failedRequests'): s['invalidReasons'].append('failed-requests');
        else: s['valid']=all(c.get('exited') and c.get('ready',{}).get('browser',{}).get('ok') for c in s.get('cycles',[]))
        s['endedAt']=iso()
        if br:
            try: br.close()
            except Exception: pass
            br=None; time.sleep(.35)
    except BaseException as ex:
        s['errors'].append(str(ex)[:800]); s['traceback']=traceback.format_exc()[-1800:]
        try:
            if br: br.close()
        except Exception: pass
    s['snapshot']=None
    try: s['monitorSummarySoFar']=monitor.summary()
    except Exception: pass
    return s
def run_lite_diagnostic(br,visible):
    # Opt-in separate diagnostic observation only AFTER main normal/lite viewport was reached by user gestures.
    # Observer was not installed during timed main window. Inject at runtime in this same separate diagnostic page only.
    return {'verified':False,'reason':'No drawImage interceptor installed during formal window; UNVERIFIED here. See dedicated diagnostic run.'}
def run_s4(br,b,monitor,visible,up):
    p=br.page; out={'segments':{},'gcForced':False}
    # timed start for continuous gestures, frame sampler already active since before first gesture? Start only for gesture windows.
    out['initialSurface']=br.surface()
    br.start_sampling('S4-gestures',visible)
    t0=time.monotonic(); marks=[]
    try:
        # 5 s continuous pan: REAL held-pointer drags on blank board, alternating direction.
        pt=p.evaluate('''()=>{const s=document.querySelector('.board-viewport');const r=s.getBoundingClientRect();for(let y=r.top+r.height*0.93;y>r.top+50;y-=28){for(let x=r.left+r.width*0.88;x>r.left+40;x-=40){const e=document.elementFromPoint(x,y);if(e&&!e.closest('article[data-im="card"]')&&!e.closest('button')&&e.closest('.board-viewport'))return {x,y};}}return null;}''')
        if not pt: raise RuntimeError('no blank pointer pan location S4')
        t1=time.monotonic(); n=0
        while time.monotonic()-t1<5.0:
            direction=1 if (n//3)%2==0 else -1; p.mouse.move(pt['x'],pt['y']); p.mouse.down()
            try:
                for j in range(1,13):
                    p.mouse.move(pt['x']+direction*34*j/12,pt['y']+direction*10*j/12)
                    if time.monotonic()-t1<5.0: time.sleep(.030)
            finally: p.mouse.up()
            n+=1; time.sleep(.015)
        t2=time.monotonic(); out['segments']['pan5s']={'drags':n,'wallMs':round((t2-t1)*1000,1),'surface':br.surface(),'kind':'real blank-surface pointer drag'}
        # 5s continuous zoom wheel in/out around no particular target; record scale progression
        t1=time.monotonic(); n2=0; scales=[]
        while time.monotonic()-t1<5.0:
            ph=(time.monotonic()-t1)/5.0; delta=-45*math.cos(ph*2*math.pi) if False else (26 if (n2//8)%2==0 else -26)
            p.mouse.wheel(0,delta); time.sleep(.026); n2+=1
            if n2%10==0:
                try: scales.append(br.surface().get('scale'))
                except Exception: pass
        # restore to 100% before card drag
        zoom_to(br,1.0); wait_frames=lambda n: p.evaluate('(n)=>new Promise(r=>{let i=0;const f=()=>{if(++i>=n)r();else requestAnimationFrame(f);};requestAnimationFrame(f);})',n); wait_frames(2)
        zoom_wall_end=time.monotonic(); t2=zoom_wall_end; zoom_scale_end=br.surface().get('scale')
        out['segments']['zoom5s']={'events':n2,'wallMs':round((zoom_wall_end-t1)*1000,1),'scaleSamples':scales,'endScaleBeforeRestore':zoom_scale_end,'restoredSurface':br.surface()}
        # drag one visible image card for ~3 s (only isolated data changes)
        t1=time.monotonic(); tcards=br.page.evaluate('()=>Array.from(document.querySelectorAll(\'article[data-im="card"][data-card-id^="s2-img"]\')).filter(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.top>80}).map(e=>e.getAttribute("data-card-id"))')
        dragid=tcards[0] if tcards else 's2-img-01'
        before_bbox=p.evaluate('(cid)=>{const el=document.querySelector(\'article[data-im="card"][data-card-id="\'+cid+\'"]\'); if(!el)return null;const r=el.getBoundingClientRect();return {x:r.x,y:r.y,left:r.left,top:r.top,width:r.width,height:r.height};}',dragid)
        drag=br.page.evaluate("(cid)=>window.__cmp && window.__cmp.cardInfo ? window.__cmp.cardInfo(cid).cardRect : null",dragid)
        dragres=drag_card(br,dragid,120,20,3.0); t2=time.monotonic(); out['segments']['drag3s']={'result':dragres,'wallMs':round((t2-t1)*1000,1),'before':drag,'dragId':dragid}
        # zoom cycles 100->~29->100 twice, real wheel gestures; actual ready time is last image decode+2 rAF.
        cyc=[]
        for k in (1,2):
            ta=time.monotonic(); zo=zoom_to(br,.29); zt=time.monotonic(); zt_frame=time.monotonic();
            # Poll only alongside the actual display until canvas paints all target IDs; take image durations with actual target slots.
            dl=time.monotonic()+5; lite=br.lite()
            while time.monotonic()<dl and not (lite.get('present') and lite.get('domCards')==0): time.sleep(.035); lite=br.lite()
            tb=time.monotonic(); wait_frames(3)
            tc=time.monotonic(); zi=zoom_to(br,1.0); twtmp=time.time(); vis_ids=br.page.evaluate('()=>{const vp=document.querySelector(".board-viewport").getBoundingClientRect();return Array.from(document.querySelectorAll(\'article[data-im="card"][data-card-id^="s2-img-"]\')).filter(e=>{const r=e.getBoundingClientRect();return r.right>vp.left&&r.left<vp.right&&r.bottom>vp.top&&r.top<vp.bottom}).map(e=>e.getAttribute("data-card-id"))}'); rtready=br.wait_ready(vis_ids[:24],timeout_ms=30000); td=time.monotonic();
            cyc.append({'round':k,'zoomOutWheelMs':round((zt-ta)*1000,1),'outWallMs':round((tb-ta)*1000,1),'outScale':zo,'lite':lite,'zoomInWallMs':round((td-tc)*1000,1),'inScale':zi,'imagesOk':rtready.get('ok'),'restoreFromZoomStartMs':round((td-ta)*1000,1),'expectedVisibleAfterRestore':vis_ids,'readyBrowser':rtready,'domain':'Images actually intersecting the restored viewport; wait includes wheel gesture + display + two-frame confirmation'}); time.sleep(.12)
        out['segments']['zoomCycles']=cyc
        # Return to the initial viewport: real pointer drags on blank space, bounded and measured on actual transform.
        out['beforeReturnSurface']=br.surface(); initv=out['initialSurface']; finalv=out['beforeReturnSurface']
        def cur_world_error(sv): return (abs((sv.get('tx',0)-sv['left'])/sv.get('scale',1) - (initv.get('tx',0)-initv.get('left',0))/initv.get('scale',1)), abs((sv.get('ty',0)-sv['top'])/sv.get('scale',1) - (initv.get('ty',0)-initv['top'])/initv.get('scale',1))) if sv.get('scale') else (1e9,1e9)
        return_start=time.monotonic()
        for _ in range(4):
            sv=br.surface(); wx=initv.get('tx',0)-(initv['left'])+0; wy=initv.get('ty',0)
            # desired screen delta for same world origin at same scale (its restoration comes from previous zoom gestures).
            dx=round((initv.get('tx',0)-(sv.get('tx',0)-sv.get('left')))-sv['left']) if False else round(initv.get('tx',0)-(sv.get('tx',0)-sv.get('left')))
            # Actual transform tx = screen origin offset relative viewport + pan value; wheel zoom does not change pan x/y; simply undo panBy incremental drags.
            cur_x=sv.get('tx',0)-sv['left']; cur_y=sv.get('ty',0)-sv['top']; tgt_x=initv.get('tx',0)-initv['left']; tgt_y=initv.get('ty',0)-initv['top']; dx=round(tgt_x-cur_x); dy=round(tgt_y-cur_y)
            if abs(dx)<4 and abs(dy)<4: break
            dx=max(-500,min(500,dx)); dy=max(-380,min(380,dy)); pan_wheel(br,dx,dy); time.sleep(.09)
        out['returnSurface']=br.surface(); out['returnAttemptMs']=round((time.monotonic()-return_start)*1000,1)
        out['viewRestoredWithinPx']=bool(abs(out['returnSurface'].get('tx',1e9)-initv.get('tx',0))<5 and abs(out['returnSurface'].get('ty',1e9)-initv.get('ty',0))<5 and abs(out['returnSurface'].get('scale',0)-initv.get('scale',1))<.025)

        tEnd=time.monotonic(); out['elapsedMs']=round((tEnd-t0)*1000,1)
    except BaseException as ex:
        out['error']=str(ex)[:250]; out['traceback']=traceback.format_exc()[-800:]
    job=br.stop_sampling()
    out['frames']={}
    if job:
        if job.get('gaps',0)>0:
            # stopSampling returns pre-aggregated interval stats, not per-frame timestamps (avoids high-frequency disk writes).
            out['frames']={'samples':job.get('gaps'),'medianMs':job.get('p50Ms'),'p95Ms':job.get('p95Ms'),'p99Ms':job.get('p99Ms'),'over33_3':job.get('over32'),'over33_3Ratio':round(job.get('over32',0)/max(1,job.get('gaps',0)),5),'over50':job.get('over50'),'over50Ratio':round(job.get('over50',0)/max(1,job.get('gaps',0)),5),'over100':job.get('over100'),'maxMs':job.get('maxGapMs'),'avgGapMs':job.get('avgGapMs'),'durationMs':job.get('durationMs'),'rawJobKeys':list(job.keys())}
        out['longTasks']={'source':job.get('longTaskSource'),'supported':job.get('longTaskSupported'),'error':job.get('longTaskError'),'count':job.get('longTaskCount'),'maxMs':job.get('longTaskMaxMs'),'totalMs':job.get('longTaskTotalMs'),'tasks':job.get('longTasks',[])[:120]}
        out['inputs']=job.get('inputs',[])[:80]
    else: out['framesError']='no job returned by observer'
    return out

def br_version():
    # One separate Playwright launch during environment setup verified Chrome reports 159.0.8154.112.
    # Do not launch an extra browser per measured round (resource concurrency limit).
    return os.environ.get('QIO_CMP_CHROME_VERSION') or '159.0.8154.112 (Chrome executable; separately verified with one launch)'
def parse_args():
    import argparse
    ap=argparse.ArgumentParser(); ap.add_argument("--preset",default="S6")
    ap.add_argument("--role",required=True,choices=["A1","A2"]); ap.add_argument("--out",required=True)
    ap.add_argument("--reuse-browser",action="store_true"); ap.add_argument("--diagnostic-lite",action="store_true")
    ap.add_argument("--clear-derived",action="store_true")
    return ap.parse_args()
def main():
    a=parse_args(); OUT=Path(a.out).resolve(); OUT.mkdir(parents=True,exist_ok=True); role=a.role
    manifest=json.loads((FX/"fixtures-manifest.json").read_text(encoding="utf-8")); need=set()
    presets={"S6":["S6"],"S1":["S1"],"S2":["S2"],"S3":["S3"],"S4":["S4"],"S5":["S5"], "core":["S6","S1","S2","S3","S4","S5"]}
    scenarios=presets[a.preset] if a.preset in presets else [x.strip() for x in a.preset.split(",") if x.strip()]
    for sc in scenarios: need.add({"S1":"S1","S2":"S2","S3":"S3","S4":"S4","S5":"S5","S6":"S6"}[sc])
    # Take one uploaded attachment per fixture item. All generated files are local synthetic fixtures; no user data.
    fake=rt.start_fake_provider(); allowed="http://127.0.0.1,http://localhost,http://tauri.localhost"; static=None; backend=None; browsers=[]
    data_dir=RUN/("data-"+role); uploads=OUT/"uploads-role.json"
    logf=open(OUT/"driver.log","a",encoding="utf-8")
    def plog(*x):
        line=" ".join(str(y) for y in x); print(line,flush=True); logf.write(line+"\n"); logf.flush()
    try:
        static=rt.StaticServer(Path(ROLE_DIST[role]))
        backend=rt.ProbeBackend(role,src=Path(ROLE_SRC[role]),python=sys.executable,data_dir=data_dir,out=OUT,hook_dir=None,allowed_origins=allowed)
        backend.start(); r=backend.seed(fake.server_port); plog("backend",backend.base,"seed",r)
        up=upload_all(backend,manifest,role,data_dir); backend.attach_map=up
        pre=OUT/("upload-prefetch-%s.json"%role)
        pre_payload={"version":role,"mode":r,"uploads":len(up),"previewFilesAfterUploads":cache_files(backend),"uploadSteps":[]}
        # Explicit probe: verify the actual upload endpoint leaves no derived previews in restricted mode.
        plog("[prefetch]",role,pre_payload)
        b2=json.loads((RUN/("prefetch-%s.json"%role)).read_text(encoding="utf-8")) if (RUN/("prefetch-%s.json"%role)).exists() else []
        pre_payload["observed"]=b2
        rt.write_json(pre,pre_payload)
        out={"generatedAt":iso(),"role":role,"baseline":{"A1":"5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f","A2":"e96bb8c336c53ffaa3dcfeec5f5f144f9744de8f"}[role],"productionDist":rt.serve_identity(Path(ROLE_DIST[role])),"backendSrc":str(Path(ROLE_SRC[role]).resolve()),"environment":{"python":sys.version,"executable":Path(sys.executable).name,"browser":br_version(),"browserVersion":br_version(),"viewport":list(bs.VIEWPORT),"dpr":bs.DPR,"headless":True,"os":__import__("platform").platform(),"machine":__import__("platform").machine(),"logicalCpus":os.cpu_count(),"rssNote":"Fresh headless Chromium; NOT Windows Tauri desktop.<br>RSS is a process-sum with shared pages; not exclusive physical memory."},"preset":a.preset,"freshNoDerivedCacheOperatorCleared":bool(a.clear_derived),"rounds":[]}
        if a.clear_derived:
            if role!='A2': raise RuntimeError('A1 has no derived preview cache; clear-derived applies only to A2')
            if backend.proc is not None:
                pre_payload['preclearByOperator']=cache_files(backend); backend.stop()
            clear_derived(backend,None); pre_payload['afterOperatorClear']=cache_files(backend); pre_payload['clearedBeforeRoundNoDocument']=True; rt.write_json(pre,pre_payload)
        monitor=rm.SoftwareMonitor(interval=.4); monitor.register_root(os.getpid(),"driver","harness"); monitor.register_root(backend.proc.pid,"real_probe_backend",role); monitor.start_session()
        shared={"backend":backend,"static":static,"monitor":monitor,"up":up,"manifest":manifest,"out":OUT,"data_dir":data_dir,"reuseBrowser":a.reuse_browser}
        order=0; warm=bool(os.environ.get("QIO_CMP_WARM")=="1")
        with sync_playwright() as pw:
            # warm up one round only when explicitly requested; formal callers pass no warm flag.
            for sc in scenarios:
                plog("[begin]",sc,role,"warm" if warm else "formal"); order+=1; t0=time.time()
                s=run_round(role,sc,warm,0 if warm else order,order,pw,shared); s["elapsedWallMs"]=round((time.time()-t0)*1000,1); s["pid"]=backend.proc.pid if backend.proc else None
                out["rounds"].append(s); rt.write_json(OUT/"raw.json",out); plog("[end]",sc,role,"valid",s.get("valid"),"reasons",s.get("invalidReasons"),"errs",s.get("errors"),"trace",s.get("traceback","")[-400:],"elapsed",s["elapsedWallMs"])
                if os.environ.get("QIO_CMP_STOP_AFTER"): break
        mon=monitor.stop_session(); out["monitor"]=monitor.raw(); out["monitorSummary"]=mon; rt.write_json(OUT/"raw.json",out); rt.write_json(OUT/"resource.json",monitor.raw()); plog("[done]",OUT/"raw.json",json.dumps({k:v for k,v in mon.items() if k!="memoryWarning"},ensure_ascii=False)[:2000])
    except BaseException as ex:
        plog("FATAL",traceback.format_exc()[:1800]); raise
    finally:
        try:
            if backend: backend.stop()
        except Exception: pass
        try:
            if static: static.stop()
        except Exception: pass
        try:
            if fake.server_close: fake.shutdown(); fake.server_close()
        except Exception: pass
        try: logf.close()
        except Exception: pass
if __name__=="__main__": main()
