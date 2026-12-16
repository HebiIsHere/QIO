"""Targeted memory isolation for QIO Phase3A closeout. Drives the real production app, returns only primitives, fresh context per group."""
import sys, os, json, time, argparse, datetime, gc
from pathlib import Path
ACC=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ACC/'scripts'/'legacy'))
_own=list(sys.argv)
if '--repo' not in sys.argv: sys.argv += ['--repo',os.environ['QIO_LEGACY_REPO'],'--python',os.environ['QIO_LEGACY_PY'],'--dist',os.environ['QIO_LEGACY_DIST'],'--chrome',r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe']
import browser as h
sys.argv=_own
from playwright.sync_api import sync_playwright
ap=argparse.ArgumentParser()
ap.add_argument('--out',type=Path,required=True)
ap.add_argument('--mode',default='switch')
ap.add_argument('--cycles',type=int,default=10)
ap.add_argument('--cycles-per-sample',type=int,default=5)
ap.add_argument('--warmup',type=int,default=2)
ap.add_argument('--seconds',type=float,default=0)
ap.add_argument('--snapshot-at',default='')
ap.add_argument('--headed',action='store_true')
a=ap.parse_args()
a.out.parent.mkdir(parents=True,exist_ok=True)
res={'mode':a.mode,'cycles':a.cycles,'metrics':[],'errors':[],'started':datetime.datetime.now().isoformat(),'notes':[],'actions':[]}
def persist(): a.out.write_text(json.dumps(res,ensure_ascii=False,indent=2),encoding='utf8')
persist()
with h.servers(), sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=h.a.chrome,headless=not a.headed,args=['--disable-dev-shm-usage','--no-first-run'])
    res['browser']=browser.version
    ctx=browser.new_context(viewport={'width':1440,'height':900},device_scale_factor=1)
    page=ctx.new_page(); page.set_default_timeout(15000)
    cdp=ctx.new_cdp_session(page)
    page.on('pageerror',lambda e:res['errors'].append('page: '+str(e)[:220]))
    page.goto(h.base)
    hh=page.wait_for_function("()=>document.querySelector('#composer-input')?.offsetWidth>0",timeout=30000); hh.dispose(); page.wait_for_timeout(1200)
    def point(sel):
        xy=page.evaluate("s=>{let e=document.querySelector(s);if(!e)return null;let r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}",sel)
        if not xy: raise RuntimeError('missing '+sel)
        return xy
    def stats(label,collect=False):
        cdp.send('Runtime.discardConsoleEntries')
        for _ in range(3): cdp.send('HeapProfiler.collectGarbage')
        u=cdp.send('Runtime.getHeapUsage'); d=cdp.send('Memory.getDOMCounters')
        live=page.evaluate("()=>({all:document.getElementsByTagName('*').length,conv:document.querySelectorAll('.conversation-workspace').length,planet:document.querySelectorAll('.planet-canvas').length,cards:document.querySelectorAll('article[data-im=card]').length,path:location.pathname})")
        row={'label':label,'t':datetime.datetime.now().isoformat(),'heapUsed':u['usedSize'],'heapTotal':u['totalSize'],**d,'live':live}
        res['metrics'].append(row); persist(); print(row,flush=True); return row
    def snap(name):
        f=a.out.with_name(a.out.stem+'-'+name+'.heapsnapshot')
        with open(f,'w',encoding='utf8') as fh:
            cdp.on('HeapProfiler.addHeapSnapshotChunk',lambda d:fh.write(d['chunk']))
            cdp.send('HeapProfiler.takeHeapSnapshot',dict(reportProgress=False,captureNumericValue=False))
        res['notes'].append({'snapshot':str(f),'label':name}); persist(); gc.collect()
    chat='[data-target-mode="interactive"]'; board='[data-target-mode="conversation"]'; settings='button[aria-label="设置"]'; back='[data-testid="settings-back"]'
    def click(sel,wait=None,settle=250):
        xy=point(sel); page.mouse.click(xy[0],xy[1])
        if wait:
            hh=page.wait_for_function("s=>{const e=document.querySelector(s);return !!e&&e.getBoundingClientRect().width>0}",arg=wait,timeout=15000)
            hh.dispose()
        page.wait_for_timeout(settle)
    def cycle():
        click(chat,board); click(board,chat)
    def idle(ms): page.wait_for_timeout(ms)
    try:
        if a.mode=='idle':
            stats('initial'); total=a.seconds or a.cycles*0.5; steps=int(total/6); [ (idle(6000),stats('idle_%d'%i)) for i in range(steps)]
        elif a.mode=='switch':
            stats('initial')
            for i in range(a.warmup): cycle()
            stats('warm')
            done=0; block=0; start_wall=time.time()
            while done<a.cycles or (a.seconds and time.time()-start_wall<a.seconds):
                for _ in range(a.cycles_per_sample):
                    cycle(); done+=1
                stats('block_%d_n%d'%(block,done)); block+=1
                if a.snapshot_at and block==int(a.snapshot_at): snap('block%d'%block)
                if a.seconds and time.time()-start_wall>=a.seconds: break
            idle(2000); stats('final_idle')
        elif a.mode=='board_settings':
            stats('initial')
            def board_cycle(i):
                click(chat,board); page.wait_for_timeout(600)
                page.mouse.move(700,450)
                for z in [-120,-120,120,120]: page.mouse.wheel(0,z); page.wait_for_timeout(30)
                if i==0:
                    page.mouse.dblclick(1000,650); page.wait_for_timeout(700); page.keyboard.press('Escape'); page.wait_for_timeout(200)
                info=page.evaluate("() => [...document.querySelectorAll('[data-im=\"card\"]')].slice(0,1).map(e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,id:e.dataset.cardId}})")
                if info:
                    r=info[0]; x=r['x']+r['w']*0.5; y=r['y']+18
                    page.mouse.move(x,y); page.mouse.down(); page.mouse.move(x+30,y+20,steps=4); page.mouse.up(); page.wait_for_timeout(300)
                click(board,chat)
            for i in range(a.warmup): board_cycle(i)
            stats('after_board')
            for i in range(a.cycles):
                click(settings,back); page.wait_for_timeout(200); click(back,chat); page.wait_for_timeout(120)
                if i%5==0: stats('settings_%d'%i)
            stats('final')
            if a.snapshot_at: snap('final')
        else: raise RuntimeError('unknown mode '+a.mode)
    except Exception as ex:
        res['errors'].append('driver: '+repr(ex)[:500]); persist(); print('ERR',repr(ex),flush=True)
        try: page.screenshot(path=str(a.out.with_suffix('.error.png')))
        except Exception: pass
    try: browser.close()
    except Exception: pass
res['finished']=datetime.datetime.now().isoformat(); persist(); print('DONE',flush=True)