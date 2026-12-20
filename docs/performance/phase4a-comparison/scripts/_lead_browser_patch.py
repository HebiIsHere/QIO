# -*- coding: utf-8 -*-
"""Lead-owned amendments to Agent B browser_session; keeps all calls observational. READ ONLY observation."""
import json, time, statistics, datetime
from pathlib import Path
import browser_session as bs

def ready_probe(session, ids, timeout_ms=60000):
    """Poll card image facts and require two rAFs after first valid. Run entirely in the page; returns ms. Uses production card selector and natural dims."""
    ids=list(dict.fromkeys(ids))
    return session.page.evaluate("""({ids,timeoutMs}) => new Promise(resolve => {
      const S=window.__cmp; const t0=performance.now(), deadline=t0+timeoutMs; const first={}; let pending=new Set(ids), checks=0, done=null, latest={};
      function phaseOne(){ checks++; for(const id of Array.from(pending)){ const info=S.cardInfo(id); latest[id]=info; } requestAnimationFrame(t1 => requestAnimationFrame(t2 => {
        for(const id of Array.from(pending)){ const info=S.cardInfo(id); latest[id]=info; if(info.ok && (info.img.complete && info.img.naturalWidth>0 && info.img.naturalHeight>0 && info.img.visible || info.canvas.visible && info.canvas.width>0 && info.canvas.present) && info.cardIntersectsViewport){
           if(first[id]===undefined)first[id]=t2; if(t2-first[id]>=15 && t2-t1>=15){ if(t2-first[id]===0) throw new Error("rAF timestamp same"); pending.delete(id); latest[id]=info; } } else { first[id]=undefined; } }
        if(!pending.size){ return resolve({ok:true,started:t0,allComplete:performance.now(),firstByCard:first,firstValid:Math.min(...Object.values(first)),checks,latest}); }
        if(performance.now()>=deadline)return resolve({ok:false,started:t0,pending:Array.from(pending),firstByCard:first,latest,checks});
        phaseOne(); })); } phaseOne(); })""",{"ids":ids,"timeoutMs":timeout_ms})

def ready(session, ids, timeout_ms=60000):
    return ready_probe(session,ids,timeout_ms)

def click_or_wait(session, selecting, timeout=25000):
    session.page.click(selecting,timeout=timeout)

def metrics(session):
    return session.static_memory_and_counters()
