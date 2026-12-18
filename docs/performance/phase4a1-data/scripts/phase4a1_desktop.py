# -*- coding: utf-8 -*-
"""Phase 4A1 Windows Tauri Release (T) desktop light acceptance. Lead-run."""
from __future__ import annotations
import argparse, datetime, hashlib, json, os, re, shutil, sys, time, traceback, urllib.parse, urllib.request
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = Path(r'D:\qio-dev\worktrees\qio-p4a1-lead')
SCRIPTS = ROOT / 'docs/performance/phase3b-data/scripts'
if str(SCRIPTS) not in sys.path: sys.path.insert(0, str(SCRIPTS))
ACC = Path(r'D:\qio-dev\QIO_Phase4A1_Acceptance')
OUT = ACC / 'desktop'
def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')
def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for c in iter(lambda: f.read(1<<20), b''): h.update(c)
    return h.hexdigest()
def write_json(p,obj):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
def card(cid,x,y,**kw):
    c={'id':cid,'kind':kw.get('kind','text'),'content':kw.get('content',''),'x':float(x),'y':float(y),'w':float(kw.get('w',240)),'h':float(kw.get('h',150)),'meta':kw.get('meta',{}),'checked':False,'hidden':False,'folded':False,'bookmarked':False,'deleted':False,'createdAt':'2026-12-19T00:00:00.000Z','updatedAt':'2026-12-19T00:00:00.000Z','version':1}
    return c
def image_card(cid,x,y,att,name,*,w=240,h=160,dw=3200,dh=2400):
    return card(cid,x,y,kind='file',content='',meta={'name':name,'file':{'name':name,'attachmentId':att,'size':0},'display':{'width':dw,'height':dh,'aspectRatio':round(dw/dh,6)}},w=w,h=h)
def mixed_board(up):
    created=up['created']; cards=[]
    names={k:created[k]['name'] for k in created}
    def att(key): return created[key]['attachmentId']
    keys=['img01','img02','img03','img04','img05','img06','img07','img08']
    # rows 0-1: 8 distinct HD images x 2 cards each = 16 image cards (8 attachments, repeat refs); fit in 1200x800 desktop viewport at scale 1
    for r in range(2):
        for c in range(4):
            n=r*4+c+1; k=keys[r*4+c]
            cards.append(image_card('hd%02d-a'%n, 30+c*225, 28+r*178, att(k), names[k], w=198,h=132))
            cards.append(image_card('hd%02d-b'%n, 30+c*225+96, 28+r*178+14, att(k), names[k], w=198,h=132))
    cards.append(image_card('hd-long', 30, 392, att('long'), names['long'], w=140,h=700,dw=1200,dh=6000))
    cards.append(image_card('hd-portrait', 195, 400, att('portrait'), names['portrait'], w=180,h=270,dw=2000,dh=3000))
    # 80 mixed ordinary cards below (text / reply markdown / code / url)
    idx=0
    for r in range(8):
        for c in range(10):
            idx+=1; cid='mx%03d'%idx; x=36+c*114; y=1500+r*116
            if idx%4==0:
                cards.append(card(cid,x,y,kind='reply',meta={'name':'记录卡 %03d'%idx,'title':'复核 %03d'%idx},w=104,h=96,content='# 记录 %03d\n\n| 项目 | 结果 |\n| --- | --- |\n| 样本 | 100 |\n\n> 引用：本地合成数据。\n\n- 要点一\n- 要点二'%idx))
            elif idx%4==1:
                cards.append(card(cid,x,y,kind='code',meta={'name':'sample-%03d.ts'%idx,'language':'typescript'},w=104,h=96,content='export const sample_%03d = (x: number) => x * 2;'%idx))
            elif idx%4==2:
                cards.append(card(cid,x,y,kind='url',meta={'name':'参考链接 %03d'%idx,'href':'https://example.invalid/reference/%03d'%idx},w=104,h=96,content='https://example.invalid/reference/%03d'%idx))
            else:
                cards.append(card(cid,x,y,kind='text',meta={'name':'文字卡 %03d'%idx},w=104,h=96,content='合成文字卡 %03d：普通文本、不引用图片附件。'%idx))
    cards.append(card('mx-feature', 430, 420, kind='reply', w=360,h=230, meta={'name':'混合板说明','title':'验收说明'}, content='# 桌面验收\n\n**100 张混合卡**：8 张不同高清图 × 2 条重复引用、长图、竖图、文字 / Markdown / 代码 / 链接。\n\n> 仅本地合成数据；不调用真实模型。\n\n- 普通查看\n- 缩放轻量\n- 详情复用\n\n```python\nfor i in range(3):\n    print(i)\n```'))
    return cards
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--native',default=str(ACC/'build/native-T'))
    ap.add_argument('--out',default=str(OUT))
    ap.add_argument('--model-cache',default=r'D:\qio-dev\QIO_Phase3B_Closeout\raw\final-desktop\run-evidence\runtime\model-cache\bge-small-zh-v1.5')
    ap.add_argument('--screenshots',default=str(ROOT/'docs/performance/phase4a1-data/screenshots'))
    ap.add_argument('--exe-sha-expected',default='')
    a=ap.parse_args()
    out=Path(a.out).resolve(); out.mkdir(parents=True,exist_ok=True)
    shots=Path(a.screenshots); shots.mkdir(parents=True,exist_ok=True)
    summary={'kind':'phase4a1-windows-tauri-release-desktop','startedAt':now_iso(),'isTauriRelease':True,'ok':False,'errors':[],'steps':{},'screenshots':[],'pageErrors':[],'summary':{}}
    native=Path(a.native); exe_src=native/'qio-T.exe'; sidecar_src=native/'qio-backend.exe'
    exe_sha=sha256(exe_src); sidecar_sha=sha256(sidecar_src)
    summary['artifacts']={'exePath':str(exe_src),'exeSha256':exe_sha,'exeBytes':exe_src.stat().st_size,'sidecarSha256':sidecar_sha,'sidecarBytes':sidecar_src.stat().st_size,'note':'Tauri Release custom-protocol exe built from worktree sink with frozen dist-T; sidecar built from same backend src by PyInstaller 6.22.3'}
    if a.exe_sha_expected and exe_sha!=a.exe_sha_expected:
        summary['errors'].append({'stage':'artifact','error':'exe SHA mismatch expected=%s actual=%s'%(a.exe_sha_expected,exe_sha)})
        write_json(out/'desktop-summary.json',summary); print('EXE SHA MISMATCH',flush=True); return summary
    runroot=out/'isolated-app'; runroot.mkdir(parents=True,exist_ok=True)
    for name in ('qio-T.exe','qio-backend.exe','qio-uninstall-helper.exe','qio-update-helper.exe','models.json','python-runtime'):
        src=native/name
        if not src.exists(): continue
        dst=runroot/name
        if dst.exists():
            if src.is_dir(): shutil.rmtree(dst)
            else: dst.unlink()
        if src.is_dir(): shutil.copytree(src,dst)
        else: shutil.copy2(src,dst)
    exe=runroot/'qio-T.exe'
    summary['artifacts']['runCopyExeSha256']=sha256(exe); summary['artifacts']['runCopyExe']=str(exe)
    summary['artifacts']['runCopySidecarSha256']=sha256(runroot/'qio-backend.exe')
    run_evid=ACC/'desktop'/'run-evidence'; (run_evid/'runtime').mkdir(parents=True,exist_ok=True)
    os.environ['QIO_F_EVIDENCE_DIR']=str(run_evid)
    import phase3b_f_runtime as R
    import phase3b_f_desktop as FD
    import phase3b_f_final_desktop as FDF
    import phase3b_f_core as CORE
    R.EVIDENCE=run_evid
    cache=run_evid/'runtime'/'model-cache'/'bge-small-zh-v1.5'; cache.mkdir(parents=True,exist_ok=True)
    for f in Path(a.model_cache).iterdir():
        if f.is_file():
            dst=cache/f.name
            if not dst.exists(): shutil.copy2(f,dst)
    if not (cache/'model.onnx').is_file(): raise RuntimeError('model cache staging failed')
    srv=R.start_fake_provider()
    sess=None
    try:
        data_dir=out/'app-data'; webview_dir=out/'webview-data'
        sess=FD.TauriSession(str(exe),data_dir,webview_dir)
        t_launch=time.time(); sess.start(timeout=75)
        summary['launch']={'launchWallMs':round((time.time()-t_launch)*1000.0,1),'pid':sess.proc.pid,'cdpVersion':sess.cdp_version}
        sess.api=sess.backend_info()
        summary['backend']={'port':sess.api['port'],'tokenPresent':bool(sess.api.get('token'))}
        summary['health']=sess.wait_ready(60)
        wv=sess.webview_cmdline() or ''
        m=re.search(r'--user-data-dir=([^ ]+)',wv)
        summary['webview']={'cmdline':wv,'userDataDir':m.group(1) if m else None,'userDataDirIsolated':bool(m and Path(m.group(1)).resolve().is_relative_to(webview_dir.resolve())),'verifiedWebView2Process':'msedgewebview2.exe' in wv,'webviewExeNameQioT':('--webview-exe-name=%s'%exe.name) in wv}
        if not summary['webview']['userDataDirIsolated']: raise RuntimeError('WebView2 user-data-dir not isolated: %r'%summary['webview']['userDataDir'])
        summary['onboardingAfterSeed']=sess.seed_fake(srv.server_port)
        sess.page.reload(wait_until='load',timeout=30000); sess.page.wait_for_function('() => document.body.innerText.length > 0',timeout=30000); sess.page.wait_for_timeout(500)
        sess.page_errors=[]; sess.page.on('pageerror',lambda e:sess.page_errors.append(str(e)[:400]))
        try:
            dlg=sess.page.evaluate("""() => { const b=document.querySelector('[role=\"dialog\"] .onboarding-close'); if(!b) return null; const r=b.getBoundingClientRect(); if(r.width<2) return null; return {x:r.x+r.width/2,y:r.y+r.height/2}; }""")
            if dlg:
                sess.page.mouse.click(dlg['x'],dlg['y']); sess.page.wait_for_timeout(350); summary['steps']['closedOnboarding']=True
        except Exception: pass
        summary['steps']['launch']={'url':sess.page.url,'title':sess.page.title(),'backendPort':sess.api['port'],'bodySample':sess.page.evaluate("() => (document.body.innerText||'').slice(0,180)")}
        started=sess.page.evaluate("() => !!document.querySelector('.board-surface')")
        if not started:
            FDF.click_button(sess.page,['[data-target-mode=\"interactive\"]'],'互动模式')
            sess.page.wait_for_function("() => !!document.querySelector('.board-surface')",timeout=30000); sess.page.wait_for_timeout(700)
        summary['steps']['enterInteractive']={'ok':True,'url':sess.page.url,'stagePresent':sess.page.evaluate("() => !!document.querySelector('.board-viewport .board-surface')")}
        bid=None
        for _ in range(30):
            bid=FDF.discover_board_id(sess)
            if bid: break
            sess.page.wait_for_timeout(250)
        if not bid: bid='board_default'
        summary['boardId']=bid
        fixtures_dir=ACC/'probe-final'/'fixtures'
        manifest=json.loads((fixtures_dir/'fixtures-manifest.json').read_text(encoding='utf-8'))
        up={'created':{},'failed':{}}
        for it in list(manifest['images'])+list(manifest.get('extras',[])):
            raw=(fixtures_dir/it['file']).read_bytes()
            req=urllib.request.Request('http://127.0.0.1:%d/api/attachments/upload'%sess.api['port'],data=raw,headers={'Authorization':'Bearer '+sess.api['token'],'Content-Type':'application/octet-stream','X-QIO-Name':urllib.parse.quote(it['file']),'X-QIO-Source-Kind':'browser_upload'},method='POST')
            try:
                with urllib.request.urlopen(req,timeout=90) as r: res=json.loads(r.read())
                att=res.get('attachment') or res; up['created'][it['key']]={'attachmentId':att.get('id') or att.get('attachment_id'),'name':it['file'],'size':it.get('bytes'),'width':it.get('width',3200),'height':it.get('height',2400)}
            except Exception as ex: up['failed'][it['key']]=str(ex)[:240]
        if up['failed']: raise RuntimeError('desktop fixture upload failed: '+json.dumps(up['failed'])[:500])
        summary['uploaded']={k:{'attachmentId':v['attachmentId'],'name':v['name'],'size':v['size']} for k,v in up['created'].items()}
        cards=mixed_board(up)
        cur=sess.req('/api/interactive/boards/%s/state'%bid); seq=int(cur.get('seq') or 0)
        payload={'boardId':bid,'seq':seq,'cards':cards,'groups':[],'links':[],'selection':[],'participationVersion':1}
        put=sess.req('/api/interactive/boards/%s/state'%bid,{'state':payload,'reason':'phase4a1-desktop-synthetic-fixture'},method='PUT')
        sess.page.evaluate("(a)=>{for(const k of a.keys){localStorage.setItem('qio-board-view:'+k, JSON.stringify({x:0,y:0,scale:1}));} localStorage.setItem('qio-board-hint-seen','1');}",{'keys':[bid,'board_default']})
        sess.page.reload(wait_until='load',timeout=30000)
        sess.page.wait_for_function("() => !!document.querySelector('.board-surface') && document.querySelectorAll('[data-im=\"card\"][data-card-id]').length > 0",timeout=30000)
        if not sess.page.evaluate("() => !!document.querySelector('.board-viewport .board-surface')"): FDF.enter_interactive(sess,first=False)
        # network evidence from browser response events
        net={'events':[]}
        def on_resp(resp):
            try:
                u=resp.url
                if '/api/attachments/' not in u: return
                path=u.split('?')[0].split('//',1)[1].split('/',1)[1]; path='/'+path
                if not path.endswith('/content'): return
                kind='verify' if 'verify=1' in u else 'content'
                hdr=resp.headers.get('x-qio-content-version','')
                net['events'].append({'t':time.time(),'path':path,'kind':kind,'status':resp.status,'bytes':int(resp.headers.get('content-length') or 0),'hasVersionHeader':bool(hdr)})
            except Exception: pass
        sess.page.on('response',on_resp)
        sess.page.on('requestfailed',lambda r:net['events'].append({'t':time.time(),'kind':'failed','status':0,'error':str(r.failure)[:120]}))
        def net_since(t):
            ev=[e for e in net['events'] if e['t']>=t]
            return {'fullContentReads':sum(1 for e in ev if e.get('kind')=='content' and e.get('status')==200),'contentBytes':sum(e.get('bytes',0) for e in ev if e.get('kind')=='content' and e.get('status')==200),'verifyReads':sum(1 for e in ev if e.get('kind')=='verify'),'failedTransport':sum(1 for e in ev if e.get('kind')=='failed'),'events':ev}
        def state():
            try: return sess.req('/api/interactive/boards/%s/state'%bid)
            except Exception as ex: return {'error':str(ex)[:160]}
        def st_digest(st):
            s=st.get('state') or {}; cs=s.get('cards') or []
            norm=[{'id':c.get('id'),'kind':c.get('kind'),'meta':c.get('meta'),'x':c.get('x'),'y':c.get('y'),'w':c.get('w'),'h':c.get('h'),'deleted':c.get('deleted'),'folded':c.get('folded')} for c in cs]
            raw=json.dumps(norm,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
            return {'sha256':hashlib.sha256(raw).hexdigest(),'cards':len(cs),'bytes':len(raw)}
        READY_JS="""(ids) => ids.map(id => { const e=document.querySelector('[data-im=\"card\"][data-card-id=\"'+id+'\"]'); if(!e) return {id,mounted:false}; const img=e.querySelector('img[data-im=\"card-cover-img\"], img[data-im=\"card-image-detail-img\"]'); return {id,mounted:true,hasCover:!!e.querySelector('img[data-im=\"card-cover-img\"]'),hasDetail:!!e.querySelector('img[data-im=\"card-image-detail-img\"]'),ready:!!(img&&img.complete&&img.naturalWidth>0),naturalWidth:img?img.naturalWidth:0,naturalHeight:img?img.naturalHeight:0,blob:(img?String(img.currentSrc||img.src||''):'').startsWith('blob:'),state:e.getAttribute('data-card-state')||''}; })"""
        def ready_images(expected_ids,timeout_s=25.0):
            t_start=time.time(); last=None
            while time.time()-t_start<timeout_s:
                try:
                    rows=sess.page.evaluate(READY_JS,expected_ids); last=rows
                    if all(r.get('mounted') and r.get('ready') and r.get('blob') for r in rows): return {'ok':True,'elapsedMs':round((time.time()-t_start)*1000.0,1),'rows':rows}
                except Exception: pass
                time.sleep(0.05)
            return {'ok':False,'elapsedMs':round((time.time()-t_start)*1000.0,1),'rows':last}
        def snap(phase):
            s={'phase':phase,'at':now_iso(),'heap':None,'dom':None,'processes':None}
            for k,fn in (('heap',sess.heap),('dom',sess.dom)):
                try: s[k]=fn()
                except Exception as ex: s[k]={'error':str(ex)[:100]}
            try: s['processes']=FD.process_snapshot(sess.proc.pid)
            except Exception as ex: s['processes']={'error':str(ex)[:100]}
            try: s['ui']=sess.page.evaluate("() => ({domCards:document.querySelectorAll('article[data-im=\"card\"][data-card-id]').length,nodes:document.querySelectorAll('*').length,blobCoverSrcs:[...document.querySelectorAll('img[data-im=\"card-cover-img\"], img[data-im=\"card-image-detail-img\"]')].map(i=>(i.currentSrc||i.src||'')).filter(s=>s.startsWith('blob:')).length,litePainted:Number((document.querySelector('canvas[data-im=\"board-lite-canvas\"]')||{dataset:{}}).dataset.liCardCount||0)})")
            except Exception as ex: s['ui']={'error':str(ex)[:100]}
            return s
        def shot(name):
            fp=shots/name; sess.page.screenshot(path=str(fp),full_page=False); return {'name':name,'file':name,'bytes':fp.stat().st_size,'sha256':sha256(fp)}
        try:
            import psutil
            summary['ownedTree']=[{'pid':p.pid,'name':p.info.get('name'),'ppid':p.ppid()} for p in ([psutil.Process(sess.proc.pid)]+psutil.Process(sess.proc.pid).children(recursive=True))]
        except Exception as ex: summary['ownedTree']={'error':str(ex)[:120]}
        initial_image_ids=['hd%02d-%s'%(i+1,s) for i in range(8) for s in ('a','b')]
        expected_visible=initial_image_ids+['hd-long','hd-portrait']
        # ---------- normal view ----------
        t_init=time.time(); first=ready_images(expected_visible,timeout_s=30.0)
        st0=state(); dig0=st_digest(st0); seq0=st0.get('seq')
        summary['steps']['normal']={'ready':first['ok'],'readyMs':first['elapsedMs'],'expectedVisibleImageCards':len(expected_visible),'images':first['rows'],'network':net_since(t_init),'stateSeqBefore':seq,'stateSeqAfter':seq0,'businessDigest':dig0,'cardsInState':len(st0.get('state',{}).get('cards',[]))}
        summary['screenshots'].append(shot('01-normal-board.png'))
        summary.setdefault('memory',[]).append(snap('normal'))
        def blank():
            return sess.page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(const fy of [0.93,0.9,0.1,0.15,0.5]) for(const fx of [0.93,0.85,0.1,0.5]) { const x=r.left+r.width*fx, y=r.top+r.height*fy; const e=document.elementFromPoint(x,y); if(e&&e.classList&&(e.classList.contains('board-viewport')||e.classList.contains('board-surface')||e.classList.contains('board-lite-layer'))) return {x,y}; } return null; }""")
        bp=blank()
        # ---------- pan away / return ----------
        t_pan1=time.time(); pan1=FDF.drag_blank_pan(sess.page,0,-560,steps=16,point=bp) if bp else {'ok':False}
        unmounted=False; ui_after=None
        for _ in range(80):
            ui_after=sess.page.evaluate("""() => ({ids:[...document.querySelectorAll('article[data-im=\"card\"][data-card-id]')].map(e=>e.getAttribute('data-card-id')),litePainted:Number((document.querySelector('canvas[data-im=\"board-lite-canvas\"]')||{dataset:{}}).dataset.liCardCount||0),transform:getComputedStyle(document.querySelector('.board-surface')).transform})""")
            if not any(i in ui_after['ids'] for i in initial_image_ids[:8]): unmounted=True; break
            time.sleep(0.08)
        sess.page.wait_for_timeout(400)
        summary['steps']['panAway']={'ok':bool(bp),'driver':pan1,'row1Unmounted':unmounted,'row1CardsStillMounted':[i for i in initial_image_ids[:8] if i in ui_after['ids']],'row2CardsStillMounted':[i for i in initial_image_ids[8:] if i in ui_after['ids']],'litePainted':ui_after['litePainted'],'transform':ui_after['transform'],'network':net_since(t_pan1)}
        t_ret=time.time(); pan2=FDF.drag_blank_pan(sess.page,0,560,steps=16,point=bp) if bp else {'ok':False}
        ret=ready_images(expected_visible,timeout_s=30.0)
        st_ret=state()
        summary['steps']['panReturn']={'driver':pan2,'imagesOk':ret['ok'],'imagesReadyMs':ret['elapsedMs'],'images':ret['rows'],'network':net_since(t_ret),'stateSame':st_digest(st_ret)['sha256']==dig0['sha256'],'seqAfter':st_ret.get('seq')}
        # ---------- wheel zoom out -> lite, then back ----------
        ZOOM_JS="""() => { const s=document.querySelector('.board-surface'); const tr=getComputedStyle(s).transform; let sc=1; const m=tr.match(/matrix[(]([^)]+)[)]/); if(m) sc=Number(m[1].split(',')[0]); const cs=[...document.querySelectorAll('article[data-im=\"card\"][data-card-id]')]; return {scale:sc,domCards:cs.length,domImageCards:cs.filter(e=>(e.getAttribute('data-card-id')||'').startsWith('hd')).length,litePainted:Number((document.querySelector('canvas[data-im=\"board-lite-canvas\"]')||{dataset:{}}).dataset.liCardCount||0)}; }"""
        t_zout=time.time(); wheels=0; cur_ui=None
        while wheels<80:
            cur_ui=sess.page.evaluate(ZOOM_JS)
            if cur_ui['scale']<=0.31: break
            sess.page.mouse.move(bp['x'],bp['y']); sess.page.mouse.wheel(0,150); wheels+=1; sess.page.wait_for_timeout(45)
        for _ in range(100):
            cur_ui=sess.page.evaluate(ZOOM_JS)
            if cur_ui['litePainted']>0: break
            time.sleep(0.07)
        summary['steps']['zoomOutLite']={'wheelEvents':wheels,'scale':cur_ui['scale'],'domCards':cur_ui['domCards'],'domImageCards':cur_ui['domImageCards'],'litePainted':cur_ui['litePainted'],'network':net_since(t_zout),'elapsedMs':round((time.time()-t_zout)*1000.0,1)}
        summary['screenshots'].append(shot('03-lite-zoom-out.png'))
        summary.setdefault('memory',[]).append(snap('lite'))
        t_zin=time.time(); wheels_in=0
        while wheels_in<80:
            ui=sess.page.evaluate(ZOOM_JS)
            if ui['scale']>=0.995: break
            sess.page.mouse.move(bp['x'],bp['y']); sess.page.mouse.wheel(0,-150); wheels_in+=1; sess.page.wait_for_timeout(45)
        back=ready_images(expected_visible,timeout_s=30.0)
        summary['steps']['zoomBackNormal']={'wheelEvents':wheels_in,'imagesOk':back['ok'],'imagesReadyMs':back['elapsedMs'],'network':net_since(t_zin),'seqAfter':state().get('seq')}
        summary['screenshots'].append(shot('04-zoom-restored-normal.png'))
        # ---------- detail on long extreme-ratio card via real fallback eye ----------
        def toggle_visible(cid):
            return sess.page.evaluate("""(cid) => { const e=document.querySelector('[data-im=\"card\"][data-card-id=\"'+cid+'\"] [data-im=\"card-image-detail-toggle\"]'); if(!e) return null; const r=e.getBoundingClientRect(); if(r.width<2||r.height<2||r.left<0||r.top<0||r.right>innerWidth||r.bottom>innerHeight) return null; const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2); return {x:r.x+r.width/2,y:r.y+r.height/2,expanded:e.getAttribute('aria-expanded'),hitOnToggle:!!(hit&&(hit===e||e.contains(hit)))}; }""",cid)
        def wait_detail(cid,timeout_s=20.0):
            t_start=time.time(); last=None
            while time.time()-t_start<timeout_s:
                d=sess.page.evaluate("""(cid) => { const host=document.querySelector('[data-im=\"card\"][data-card-id=\"'+cid+'\"] [data-im=\"card-image-detail-host\"]'); if(!host) return {open:false}; const img=host.querySelector('img[data-im=\"card-image-detail-img\"]'); const st=host.querySelector('[data-im=\"card-image-detail\"]'); const shape=host.querySelector('[data-im=\"card-image-detail-shape\"]'); return {open:true,ready:!!(img&&img.complete&&img.naturalWidth>0),src:img?(img.currentSrc||img.src||''):'',naturalWidth:img?img.naturalWidth:0,naturalHeight:img?img.naturalHeight:0,state:st?st.getAttribute('data-image-state'):'',shape:shape?shape.innerText:''}; }""",cid)
                last=d
                if d.get('open') and d.get('ready'): return d
                time.sleep(0.05)
            return last or {'open':False}
        t_det=time.time(); tv=toggle_visible('hd-long')
        if not tv: raise RuntimeError('detail fallback button for hd-long not visible after zoom restore')
        sess.page.mouse.move(tv['x'],tv['y']); sess.page.wait_for_timeout(30); sess.page.mouse.click(tv['x'],tv['y'])
        dd=wait_detail('hd-long')
        summary['steps']['detailOpen']={'toggle':tv,'detail':dd,'readyMs':round((time.time()-t_det)*1000.0,1),'network':net_since(t_det)}
        summary['screenshots'].append(shot('05-image-detail-fullres.png'))
        tv2=toggle_visible('hd-long'); sess.page.mouse.click(tv2['x'],tv2['y']); sess.page.wait_for_timeout(300)
        closed=sess.page.evaluate("""(cid) => !document.querySelector('[data-im=\"card\"][data-card-id=\"'+cid+'\"] [data-im=\"card-image-detail-host\"]')""",'hd-long')
        cover_after_close=ready_images(['hd-long'],timeout_s=10.0)
        t_re=time.time(); tv3=toggle_visible('hd-long'); sess.page.mouse.click(tv3['x'],tv3['y']); dd2=wait_detail('hd-long')
        summary['steps']['detailReopen']={'closed':closed,'coverReadyAfterClose':cover_after_close['ok'],'detail':dd2,'network':net_since(t_re)}
        tv4=toggle_visible('hd-long'); sess.page.mouse.click(tv4['x'],tv4['y']); sess.page.wait_for_timeout(350)
        restored=sess.page.evaluate("""(cid) => !document.querySelector('[data-im=\"card\"][data-card-id=\"'+cid+'\"] [data-im=\"card-image-detail-host\"]')""",'hd-long')
        summary['steps']['detailRestore']={'closed':restored,'network':net_since(t_re)}
        # ---------- delete ONE duplicate-reference card, verify other reference still ready ----------
        target_id='hd01-b'; other_id='hd01-a'
        state_before=state(); seq_before=state_before.get('seq')
        card_pt=sess.page.evaluate("""(cid) => { const e=document.querySelector('[data-im=\"card\"][data-card-id=\"'+cid+'\"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2,left:r.left,top:r.top,w:r.width,h:r.height}; }""",target_id)
        if not card_pt or card_pt['w']<2: raise RuntimeError('delete target card not mounted/visible')
        sess.page.mouse.move(card_pt['x'],card_pt['y']); sess.page.wait_for_timeout(140)
        sess.page.mouse.click(card_pt['x'],card_pt['y']); sess.page.wait_for_timeout(280)
        t_del=time.time(); delpt=None
        for _ in range(8):
            delpt=FDF.visible_button_point(sess.page,['[data-im=\"card\"][data-card-id=\"%s\"] [data-im=\"card-icon-delete\"]'%target_id,'[data-im=\"card-toolbar\"] [data-im=\"card-icon-delete\"]','[data-im=\"card-icon-delete\"]'],None)
            if delpt: break
            sess.page.mouse.move(card_pt['x']+2,card_pt['y']+1); sess.page.wait_for_timeout(160)
        if not delpt: raise RuntimeError('visible delete toolbar button not found for duplicate card')
        sess.page.mouse.move(delpt['x'],delpt['y']); sess.page.wait_for_timeout(30); sess.page.mouse.click(delpt['x'],delpt['y'])
        # Some UIs put a confirm button in a small popover; look for '删除' confirmation if deletion not yet persisted
        st_after_delete=None; tgt=None
        for i in range(120):
            st_after_delete=state()
            tgt=next((c for c in st_after_delete.get('state',{}).get('cards',[]) if c.get('id')==target_id),None)
            if tgt is not None and tgt.get('deleted') is True: break
            if i==6:
                confirm=FDF.visible_button_point(sess.page,['[data-im=\"card-delete-confirm\"]','[role=\"dialog\"] button'],'删除')
                if confirm: sess.page.mouse.click(confirm['x'],confirm['y'])
            time.sleep(0.1)
        tgt=next((c for c in st_after_delete['state']['cards'] if c.get('id')==target_id),None)
        oth=next((c for c in st_after_delete['state']['cards'] if c.get('id')==other_id),None)
        other_ready=ready_images([other_id],timeout_s=15.0)
        summary['steps']['deleteDuplicateCard']={'targetId':target_id,'deleteButton':delpt,'targetDeleted':bool(tgt and tgt.get('deleted')),'otherRefCardStillPresent':bool(oth and not oth.get('deleted')),'otherRefStillReady':other_ready['ok'],'otherRefImage':other_ready['rows'],'seqBefore':seq_before,'seqAfter':st_after_delete.get('seq'),'deleteWallMs':round((time.time()-t_del)*1000.0,1),'network':net_since(t_del)}
        summary['screenshots'].append(shot('06-after-delete-other-ref-works.png'))
        # ---------- switch conversation -> back interactive ----------
        convpt=FDF.visible_button_point(sess.page,['[data-target-mode=\"conversation\"]'],'对话模式')
        if not convpt: raise RuntimeError('conversation mode control not visible')
        FDF.mouse_click(sess.page,convpt,wait=300)
        for _ in range(70):
            if sess.page.evaluate("() => !document.querySelector('.board-viewport .board-surface')"): break
            sess.page.wait_for_timeout(120)
        in_conv=sess.page.evaluate("() => !document.querySelector('.board-viewport .board-surface')")
        t_back=time.time()
        interpt=None
        for _ in range(20):
            interpt=FDF.visible_button_point(sess.page,['[data-target-mode=\"interactive\"]'],'互动模式')
            if interpt: break
            sess.page.wait_for_timeout(250)
        if interpt: FDF.mouse_click(sess.page,interpt,wait=300)
        for _ in range(90):
            if sess.page.evaluate("() => !!document.querySelector('.board-viewport .board-surface')"): break
            sess.page.wait_for_timeout(120)
        backboard=ready_images([i for i in expected_visible if i!=target_id],timeout_s=30.0)
        st_reenter=state(); dig_re=st_digest(st_reenter)
        summary['steps']['switchConversationAndReenter']={'leftBoardForConversation':in_conv,'returnedBoard':sess.page.evaluate("() => !!document.querySelector('.board-viewport .board-surface')"),'imagesReady':backboard['ok'],'imagesReadyMs':backboard['elapsedMs'],'images':backboard['rows'],'network':net_since(t_back),'stateSeqAfter':st_reenter.get('seq'),'stateDigestAfter':dig_re,'stateSameBusinessAsAfterDelete':dig_re['sha256']==st_digest(st_after_delete)['sha256'],'cardCount':len(st_reenter.get('state',{}).get('cards',[]))}
        summary['screenshots'].append(shot('07-reenter-board-after-conversation.png'))
        summary.setdefault('memory',[]).append(snap('final'))
        summary['pageErrors']=list(sess.page_errors)
        sm={'normalVisibleImagesReady':first['ok'],'panUnmounted':unmounted,'panReturnOk':ret['ok'],'panReturnExtraFullContentReads':summary['steps']['panReturn']['network']['fullContentReads'],'panReturnVerifyReads':summary['steps']['panReturn']['network']['verifyReads'],'zoomOutLitePainted':summary['steps']['zoomOutLite']['litePainted'],'zoomOutDomCards':summary['steps']['zoomOutLite']['domCards'],'zoomOutDomImageCards':summary['steps']['zoomOutLite']['domImageCards'],'zoomBackOk':back['ok'],'zoomBackFullContentReads':summary['steps']['zoomBackNormal']['network']['fullContentReads'],'zoomBackVerifyReads':summary['steps']['zoomBackNormal']['network']['verifyReads'],'detailOpened':bool(dd.get('open') and dd.get('ready')),'detailNatural':[dd.get('naturalWidth'),dd.get('naturalHeight')],'detailFullContentReads':summary['steps']['detailOpen']['network']['fullContentReads'],'detailVerifyReads':summary['steps']['detailOpen']['network']['verifyReads'],'deleteTargetDeleted':summary['steps']['deleteDuplicateCard']['targetDeleted'],'deleteOtherRefStillReady':other_ready['ok'],'conversationRoundTripOk':bool(in_conv and summary['steps']['switchConversationAndReenter']['returnedBoard'] and backboard['ok']),'reenterStateSame':summary['steps']['switchConversationAndReenter']['stateSameBusinessAsAfterDelete'],'pageErrorCount':len(sess.page_errors),'screenshots':len(summary['screenshots'])}
        summary['summary']=sm
        summary['ok']=bool(sm['normalVisibleImagesReady'] and sm['panReturnOk'] and sm['panReturnExtraFullContentReads']==0 and sm['panReturnVerifyReads']>=4 and sm['zoomOutLitePainted']>0 and sm['zoomOutDomCards']==0 and sm['zoomBackOk'] and sm['detailOpened'] and sm['detailNatural']==[1200,6000] and sm['detailFullContentReads']==0 and sm['detailVerifyReads']>=1 and sm['deleteTargetDeleted'] and sm['deleteOtherRefStillReady'] and sm['conversationRoundTripOk'] and sm['reenterStateSame'] and sm['pageErrorCount']==0)
    except Exception as ex:
        summary['errors'].append({'stage':'run','error':str(ex)[:700],'traceback':traceback.format_exc()[-2500:]})
    finally:
        if sess is not None:
            try: summary['pageErrors']=list(sess.page_errors)
            except Exception: pass
            try:
                import psutil
                pid=sess.proc.pid if sess.proc is not None else None
                procs_before=[p.pid for p in ([psutil.Process(pid)]+psutil.Process(pid).children(recursive=True))] if pid else []
                summary['cleanup']={'rootPid':pid,'ownedPidsBeforeStop':procs_before}
                sess.stop(); time.sleep(1.0)
                alive=[]
                for pid_ in procs_before:
                    try:
                        if psutil.pid_exists(pid_):
                            pp=psutil.Process(pid_); alive.append({'pid':pid_,'name':pp.name(),'status':pp.status()})
                    except Exception: pass
                summary['cleanup']['ownedPidsStillPresentAfterStop']=alive
                summary['cleanup']['clean']=len(alive)==0
            except Exception as ex: summary['cleanup']={'error':str(ex)[:180]}
        try: srv.shutdown()
        except Exception: pass
        summary['finishedAt']=now_iso()
        write_json(out/'desktop-summary.json',summary)
        write_json(ROOT/'docs/performance/phase4a1-data/desktop-summary.json',summary)
    print('DESKTOP RESULT ok='+str(summary.get('ok')),'errors='+json.dumps(summary.get('errors'))[:700],flush=True)
    print(json.dumps(summary.get('summary'),ensure_ascii=False),flush=True)
    return summary

if __name__=='__main__':
    main()
