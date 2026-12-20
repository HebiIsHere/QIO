# -*- coding: utf-8 -*-
"""Lead test-only resource sampler. Never modifies priority or production software.
Each row counts only explicitly attributed owned processes: tested backend (version) and
driver descendants classified by executable/Chromium type. Outer user apps are excluded.
RSS is sum (shared pages not exclusive); Private is commit private; GPU memory not claimed.
"""
import os, threading, time, statistics
import psutil

class SoftwareMonitor:
    def __init__(self, interval=0.4, logical_cpu_count=None):
        self.interval=float(interval); self.logical=logical_cpu_count or psutil.cpu_count(logical=True)
        self.pid=os.getpid(); self.samples=[]; self.roots={}; self.roles={}; self.started=None
        self._stop=threading.Event(); self._thread=None; self.phase='session'
    def register_root(self, proc, role, version):
        pid=int(getattr(proc,'pid',proc)); self.roots[pid]={'role':role,'version':version}
    def start_session(self):
        self.started=time.time(); self.samples=[]; self._stop.clear()
        psutil.cpu_percent(interval=None); self.sample_now()
        self._thread=threading.Thread(target=self._run,daemon=True,name='qio-cmp-resource'); self._thread.start()
    def _classify(self):
        found={}; version='unknown'
        # Tested backend and explicit harness roots (never any process not descended from them).
        for rp,meta in list(self.roots.items()):
            if meta['version']=='harness': continue
            version=meta['version']
            try:
                p=psutil.Process(rp); found[p.pid]=version+'/backed_process'
                # Backend is a single Python/uvicorn process; descendants counted as backend_children.
                for x in p.children(recursive=True):
                    found[x.pid]=version+'/backend_children'
            except (psutil.NoSuchProcess,psutil.AccessDenied): pass
        try:
            driver=psutil.Process(self.pid); found[driver.pid]='harness/driver'
            for x in driver.children(recursive=True):
                if x.pid in found: continue
                try:
                    name=x.name().lower()
                    if name in ('chrome.exe','msedge.exe','msedgewebview2.exe'):
                        cmd=' '.join(x.cmdline() or [])
                        if '--type=renderer' in cmd: grp='browser/renderer'
                        elif '--type=gpu-process' in cmd: grp='browser/gpu'
                        elif '--type=utility' in cmd: grp='browser/utility'
                        elif '--type=' in cmd: grp='browser/other_process'
                        else: grp='browser/main'
                        found[x.pid]=version+'/'+grp
                    elif name.startswith('node'): found[x.pid]='harness/playwright_node'
                    elif name.startswith('python'): found[x.pid]='harness/python_child'
                    else: found[x.pid]='harness/uncharacterized'
                except (psutil.NoSuchProcess,psutil.AccessDenied): pass
        except psutil.NoSuchProcess: pass
        return found,version
    def sample_now(self):
        wall=time.time(); mono=time.monotonic(); mapping,version=self._classify(); groups={}
        for pid,group in mapping.items():
            try:
                p=psutil.Process(pid)
                with p.oneshot():
                    c=p.cpu_times(); mem=p.memory_info(); t=p.num_threads()
                    g=groups.setdefault(group,{'cpuRaw':0.0,'rssBytes':0,'privateBytes':0,'n':0,'threads':0,'readBytes':0,'writeBytes':0})
                    g['cpuRaw']+=c.user+c.system; g['rssBytes']+=mem.rss; g['privateBytes']+=getattr(mem,'private',0); g['n']+=1; g['threads']+=t
                    io=p.io_counters(); g['readBytes']+=io.read_bytes; g['writeBytes']+=io.write_bytes
            except (psutil.NoSuchProcess,psutil.AccessDenied,OSError): pass
        try:
            vm=psutil.virtual_memory(); sw=psutil.swap_memory(); system={'availableBytes':vm.available,'totalBytes':vm.total,'sysCpuPct':psutil.cpu_percent(interval=None),'swapInBytes':sw.sin,'swapOutBytes':sw.sout}
        except Exception: system={}
        last=self.samples[-1] if self.samples else None; row={'t':wall,'mono':mono,'elapsedMs':round((wall-(self.started or wall))*1000,1),'phase':self.phase,'system':system,'groups':{}}
        for group,g in groups.items():
            prev=(last or {}).get('groups',{}).get(group)
            cpu=round((g['cpuRaw']-prev['cpuRaw'])/(wall-last['t'])*100/self.logical,3) if prev and wall>last['t'] else 0.0
            row['groups'][group]={'cpuPct':max(0.0,cpu),'cpuRaw':g['cpuRaw'],'rssBytes':g['rssBytes'],'privateBytes':g['privateBytes'],'n':g['n'],'threads':g['threads'],'readBytes':g['readBytes'],'writeBytes':g['writeBytes']}
        for v in (version,):
            # '1 logical CPU = 100%' normalized to machine; all added processes tested version only.
            rss=sum(g['rssBytes'] for k,g in row['groups'].items() if k.startswith(v+'/'))
            testGroups=sum(1 for k in row['groups'] if k.startswith(v+'/'))
            row['version']=v; row['testedRssBytes']=rss; row['testedCpuPct']=round(sum(g['cpuPct'] for k,g in row['groups'].items() if k.startswith(v+'/')),3)
            row['testedPrivateBytes']=sum(g['privateBytes'] for k,g in row['groups'].items() if k.startswith(v+'/'))
            row['testedReadBytes']=sum(g['readBytes'] for k,g in row['groups'].items() if k.startswith(v+'/')); row['testedWriteBytes']=sum(g['writeBytes'] for k,g in row['groups'].items() if k.startswith(v+'/'))
            row['hasBrowser']=any(g['n']>0 and k.startswith(v+'/browser/renderer') for k,g in row['groups'].items())
        self.samples.append(row)
    def _run(self):
        psutil.cpu_percent(interval=None)
        while not self._stop.wait(self.interval):
            try: self.sample_now()
            except Exception: pass
    def mark_phase(self,name): self.phase=name
    def stop_session(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0); self._thread=None
        return self.summary()
    def summary(self):
        arr=self.samples; out={'method':'psutil 400ms; sampled owned process groups only; NOT exclusive RAM; GPU/VRAM UNVERIFIED; CPU normalized by 16 logical CPUs.','logicalCpus':self.logical,'intervalS':self.interval,'samples':len(arr)}
        def stats(vals):
            if not vals: return {'n':0}
            return {'n':len(vals),'min':min(vals),'median':round(statistics.median(vals),2),'max':max(vals),'last':vals[-1]}
        def subset(v,phase=None,browser=None):
            a=[r for r in arr if r.get('version')==v and r.get('testedRssBytes') is not None]
            if phase is not None: a=[r for r in a if r.get('phase')==phase]
            if browser is True: a=[r for r in a if r.get('hasBrowser')]
            if browser is False: a=[r for r in a if not r.get('hasBrowser')]
            return a
        out['groups']={}
        for group in sorted({k for r in arr for k in r['groups']}):
            gg=[(i,r) for i,r in enumerate(arr) if group in r['groups']]
            out['groups'][group]={}
            for key in ('rssBytes','privateBytes','cpuPct','threads','n','readBytes','writeBytes'):
                vals=[r['groups'][group][key] for i,r in gg]
                out['groups'][group][key]=stats(vals)
            # IO cumulative delta accounts for newly spawned process initial counters; record raw first/last for disclosure.
            out['groups'][group]['readRawFirstLast']=[gg[0][1]['groups'][group]['readBytes'],gg[-1][1]['groups'][group]['readBytes']]
            out['groups'][group]['writeRawFirstLast']=[gg[0][1]['groups'][group]['writeBytes'],gg[-1][1]['groups'][group]['writeBytes']]
        out['byVersion']={}
        for v in ('A1','A2'):
            o={}
            o['all']={'rssSumBytes':stats([r['testedRssBytes'] for r in subset(v)]),'privateSumBytes':stats([r['testedPrivateBytes'] for r in subset(v)]),'cpuPct':stats([r['testedCpuPct'] for r in subset(v)]),'readRawFirstLast':[subset(v)[0]['testedReadBytes'],subset(v)[0]['testedReadBytes']] if subset(v) else None}
            o['sessionHarnessTotal']={'rssSumBytes':stats([r['testedRssBytes'] for r in arr if r.get('version')==v and False])}
            o['withNoBrowserAttached']={'rssSumBytes':stats([r['testedRssBytes'] for r in subset(v,browser=False)]),'cpuPct':stats([r['testedCpuPct'] for r in subset(v,browser=False)])}
            # Per-phase summaries calculated from the raw rows in the final summarizer rather than guessed here.
            out['byVersion'][v]=o
        sy=[r['system'] for r in arr if r.get('system')]
        if sy:
            out['system']={'availableGiBMin':round(min(r['availableBytes'] for r in sy)/2**30,2),'availableGiBMedian':round(statistics.median(r['availableBytes'] for r in sy)/2**30,2),'availableGiBMax':round(max(r['availableBytes'] for r in sy)/2**30,2),'sysCpuPctMean':round(statistics.mean(r['sysCpuPct'] for r in sy),2),'sysCpuPctMax':max(r['sysCpuPct'] for r in sy),'swapInDelta':sy[-1]['swapInBytes']-sy[0]['swapInBytes'],'swapOutDelta':sy[-1]['swapOutBytes']-sy[0]['swapOutBytes'],'totalBytes':sy[-1]['totalBytes']}
        return out
    def raw(self): return {'summary':self.summary(),'samples':self.samples}
