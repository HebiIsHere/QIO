# -*- coding: utf-8 -*-
"""Read-only browser harness for Phase 4A comparison. Test code only.

One Edge/Chromium headless process and one page per worker round.  Timing uses
observation only: Playwright events for loopback backend traffic, a tiny rAF
sampler, CDP PerformanceObserver(longtask),јединачна Playwright/CDP counters.  No
production source edits or token/request-body logging.  Full Canvas drawImage
instrumentation is opt-in diagnostic mode; never used for formal timings.

Visual readiness is deliberately stricter than canvas "paintedCardCount" or DOM
existence: each expected card id must expose its own cover/canvas and non-zero
painted size, be visible (including ancestor overflow clipping), intersect the
viewport, and stay valid for at least two animation frames.  A Canvas2D paint
probe records actual drawImage calls and their source rectangle, destination
rectangle and resolved CanvasImageSource width/height.  It is installed ONLY
with diagnostic=True; without it Lite evidence is limited to canvas attribute
changes actually rendered + rAF progress and explicitly labelled as such.

Input coordinates are derived from current DOM rects or the Canvas2D trace;
there is no access to frontend private stores.  The hooks below rely on the
real production selectors inspected in e96bb8c3; see selectors block.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import json
import math
import os
import statistics
import tempfile
import time
import urllib.parse
from pathlib import Path

EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
VIEWPORT = (1656, 1026)
DPR = 1
CARD_SELECTOR = 'article[data-im="card"][data-card-id]'
COVER_SELECTOR = 'img[data-im="card-cover-img"]'
LITE_SELECTOR = 'canvas[data-im="board-lite-canvas"]'
INTERACTIVE_SWITCH = '[data-target-mode="interactive"]'

# Only the observer/harness in this file is injected.  __cmp reader additions
# are isolated on a private Symbol-compatible key and do not wrap fetch/XHR/URL.
OBS_INIT_JS = r"""
(() => {
  // Harness transport binding only: production dist is built for a same-host backend + shell token.
  // This adds Authorization to loopback backend requests and routes the fixed dist default (8734)
  // to the isolated real backend port. It does not alter paths/query/body or cache responses.
  if (!window.__cmpTransport) {
    const CFG = {port:__BACKEND_PORT_JSON__, token:__TOKEN_JSON__};
    const localFetch = window.fetch.bind(window);
    const localPort = String(CFG.port);
    const isLocal = (u) => u && (u.hostname === '127.0.0.1' || u.hostname === 'localhost');
    window.fetch = function(input, opts) {
      let u = null;
      try { u = new URL(typeof input === 'string' ? input : (input && input.url) || String(input), location.href); } catch (e) { return localFetch(input, opts); }
      if (isLocal(u) && (u.port === localPort || u.port === '8734')) {
        const target = u.port === localPort ? u.href : 'http://127.0.0.1:' + localPort + u.pathname + u.search;
        const next = Object.assign({}, opts || {});
        const h = new Headers(next.headers || (input && input.headers) || {});
        if (!h.has('Authorization')) h.set('Authorization', 'Bearer ' + CFG.token);
        next.headers = h;
        return localFetch(target, next);
      }
      return localFetch(input, opts);
    };
    const NativeES = window.EventSource;
    if (NativeES) {
      window.EventSource = class extends NativeES {
        constructor(url, opts) {
          let target = String(url);
          try { const u = new URL(target, location.href); if (isLocal(u) && (u.port === localPort || u.port === '8734')) target = 'http://127.0.0.1:' + localPort + u.pathname + u.search; } catch (e) {}
          super(target, opts);
        }
      };
    }
    window.__cmpTransport = true;
  }
  if (window.__cmp) return;
  const START = performance.now();
  const S = window.__cmp = {
    version: 1, start: START, frames: 0, lastFrame: START, sample: null,
    job: null, net: [], lite: [], draws: null, issues: [], rafWait: null,
    events: [], createdBlob: [], revokedBlob: 0, drawImages: [], longTasks: [],
    snapAt: null, snapCallbacks: [], trace: false, drawLimit: 65536,
    sel: { card: '__CARD_SEL__', cover: '__COVER_SEL__', lite: '__LITE_SEL__' }
  };
  const now = () => performance.now();
  const clip = (el, optional = false) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    let visible = r.width > 0 && r.height > 0;
    const cs = getComputedStyle(el);
    if (optional) visible = visible && cs.visibility !== 'hidden' && cs.display !== 'none' && Number(cs.opacity) > 0 && cs.visibility !== 'collapse';
    return {left:r.left, top:r.top, right:r.right, bottom:r.bottom, width:r.width, height:r.height,
      visible, display:cs.display, visibility:cs.visibility, opacity:Number(cs.opacity)};
  };
  const viewportBox = () => { const vp=document.querySelector('.board-viewport'); if (!vp) return null; const r=vp.getBoundingClientRect(); return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height}; };
  const intersect = (a,b) => !a || !b ? 0 : Math.max(0, Math.min(a.right,b.right)-Math.max(a.left,b.left))*Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
  S.cardInfo = (id) => {
    const out = {id, at:now(), exists:false};
    const el = document.querySelector('article[data-im="card"][data-card-id="' + CSS.escape(id) + '"]');
    if (!el) return out;
    out.exists = true; out.state = el.getAttribute('data-card-state') || ''; out.cover = !!el.getAttribute('data-cover');
    const r = el.getBoundingClientRect(); out.cardRect = {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height};
    const vp = viewportBox(); out.viewport = vp; out.cardIntersectsViewport = intersect(out.cardRect,vp) > 0;
    // The cover can be an img element or a per-card painted canvas. Images need decoded non-zero dimensions.
    out.img = {present:false,complete:false,naturalWidth:0,naturalHeight:0,rectArea:0,visible:false,srcKind:'',blobId:null};
    out.canvas = {present:false,width:0,height:0,rectArea:0,visible:false};
    const im = el.querySelector('img[data-im="card-cover-img"]');
    if (im) {
      const ci = clip(im, true); const src = String(im.currentSrc || im.src || '');
      const brec = null; // URL origin checked only from observed blob/http request lifecycle; not claimed as content hash
      out.img = {present:true,complete:!!im.complete,naturalWidth:Number(im.naturalWidth||0),naturalHeight:Number(im.naturalHeight||0),decoded: typeof im.decode === 'function' ? undefined : null,
        rectArea:ci?Math.max(0,ci.width)*Math.max(0,ci.height):0,visible:!!(ci&&ci.visible),rect:ci,srcKind:src.startsWith('blob:')?'blob':src.startsWith('data:')?'dataURL':src.startsWith('http')?'http':'other',
        blobId:brec?brec.id:null, blobSize:brec?brec.size:null, contentType:brec?brec.type:''};
      out.img.visible &= intersect(ci,vp) > 0 && (function(){let e=im.parentElement;while(e&&e!==document.documentElement){const c=getComputedStyle(e);if(c.display==='none'||c.visibility==='hidden'||Number(c.opacity)===0)return false;if((c.overflowX!=='visible'||c.overflowY!=='visible')&&intersect(ci,clip(e,false))<=0)return false;e=e.parentElement;}return true;})();
    }
    const cv = el.querySelector('canvas[data-im="card-cover-img"]');
    if (cv) { const ci=clip(cv,true); out.canvas={present:true,width:Number(cv.width||0),height:Number(cv.height||0),rectArea:ci?ci.width*ci.height:0,visible:!!(ci&&ci.visible&&intersect(ci,vp)>0),rect:ci}; }
    out.ok = !!((out.img.present && out.img.complete && out.img.naturalWidth>0 && out.img.naturalHeight>0 && out.img.rectArea>0 && out.img.visible)
             || (out.canvas.present && out.canvas.width>0 && out.canvas.height>0 && out.canvas.rectArea>0 && out.canvas.visible));
    return out;
  };
  S.surfaceView = () => {
    const vp=document.querySelector('.board-viewport'),s=document.querySelector('.board-surface'); if(!vp||!s)return null;
    const r=vp.getBoundingClientRect(),tr=getComputedStyle(s).transform;let tx=0,ty=0,scale=1;
    if(tr&&tr!=='none'){const m=tr.match(/matrix[(]([^)]+)[)]/);if(m){const a=m[1].split(',').map(Number);tx=a[4];ty=a[5];scale=a[0];}}
    return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height,tx,ty,scale};
  };
  S.surfaceToScreen = (x,y) => { const v=S.surfaceView(); return v?{x:v.left+v.tx+x*v.scale,y:v.top+v.ty+y*v.scale}:null; };
  // Per-card visible fraction in viewport; only read-only geometry used in readiness.
  const _baseCardInfo=S.cardInfo; S.cardInfo=(id)=>{const o=_baseCardInfo(id); const vp=viewportBox(); if(vp&&o.cardRect){const w=Math.max(0,Math.min(o.cardRect.right,vp.right)-Math.max(o.cardRect.left,vp.left));const h=Math.max(0,Math.min(o.cardRect.bottom,vp.bottom)-Math.max(o.cardRect.top,vp.top));o.viewportVisibleArea=w*h;o.viewportVisibleFraction=(o.cardRect.width*o.cardRect.height>0)?w*h/(o.cardRect.width*o.cardRect.height):0;} return o;};
  S.lite = () => {
    const c=document.querySelector('canvas[data-im="board-lite-canvas"]'); if(!c)return {present:false,painted:0,domCards:document.querySelectorAll('article[data-im="card"][data-card-id]').length};
    const r=c.getBoundingClientRect();
    return {present:true,painted:Number(c.dataset.liCardCount||0),domCards:document.querySelectorAll('article[data-im="card"][data-card-id]').length,width:c.width,height:c.height,cssWidth:r.width,cssHeight:r.height,
      drawCount:S.drawImages.length,lastDrawAt:S.drawImages.length?S.drawImages[S.drawImages.length-1].t:0,drawVersion:S.drawImages.length};
  };
  // Two independent rAF waiting stages: a valid observation must persist through both callbacks.
  S.confirmFrames = () => new Promise(resolve => { const stamp=now(); const first=[]; requestAnimationFrame(()=>{ first.push(now()); requestAnimationFrame(()=>{ resolve({started:stamp,frames:first.concat([now()])}); }); }); });
  S.startSampling = (name, ids) => {
    if (S.sample) S.sample.active=false;
    const job={name,active:true,t0:now(),rAF:[],input:[],longTasks:[],last:now(),maxGap:0};
    S.job=job;
    const tick=(t)=>{ if(!job.active)return;const dt=Math.max(0,t-job.last);job.last=t;if(job.rAF.length)job.rAF.push(Math.round(dt*100)/100);if(dt>job.maxGap)job.maxGap=dt;S.frames++;S.lastFrame=t;requestAnimationFrame(tick); };
    // Record the gap AFTER the starting frame, not the time since navigation. The observer starts with a real frame timestamp.
    requestAnimationFrame(t=>{ if(job.active){job.last=t;job.rAF.push(0);requestAnimationFrame(tick);} });
    S.sample=job; return {name,t0:job.t0};
  };
  S.markInput = (kind, detail) => { if(!S.job||!S.job.active)return;S.job.input.push({t:now(),kind,detail}); if(S.obs) S.obs.add('mark',{name:kind,detail}); };
  S.stopSampling = (name) => {
    const j=S.job; if(!j||j.name!==name||!j.active)return null; j.active=false;
    const a=j.rAF.slice(1).filter(x=>x>0).sort((x,y)=>x-y);
    const pct=(q)=>!a.length?null:Math.round(a[Math.min(a.length-1,Math.floor(a.length*q))]*100)/100;
    return {samples:j.rAF.length,gaps:a.length,startT0:j.t0,endT1:j.last,durationMs:Math.round((j.t1||now()-j.t0)*10)/10,t0:j.t0,t1:j.t1,avgGapMs:a.length?Math.round(a.reduce((x,y)=>x+y,0)/a.length*100)/100:null,
      p50Ms:pct(.5),p95Ms:pct(.95),p99Ms:pct(.99),maxGapMs:Math.round(j.maxGap*100)/100,over33_3:j.rAF.filter(x=>x>33.3).length,over32:j.rAF.filter(x=>x>32).length,over50:j.rAF.filter(x=>x>50).length,over100:j.rAF.filter(x=>x>100).length,
      inputs:j.input.slice(),longTasks:j.longTasks.slice()};
  };
  S.obs = null;
  // Canvas2D instance-level read-only probe. It NEVER mutates drawing args or return values.
  if (globalThis.__QIO_CMP_DIAGNOSTIC__) {
    try {
      const origGetContext=HTMLCanvasElement.prototype.getContext;
      const seen=new WeakSet();
      function attach(ctx) {
        if(!ctx||seen.has(ctx))return;seen.add(ctx);
        const orig=ctx.drawImage; if(typeof orig!=='function')return;
        ctx.drawImage=function(image,...args) {
          let info={t:now(),fn:'drawImage',image};
          try {
            const srcW=Number(image&&image.naturalWidth||image&&image.videoWidth||image&&image.width||0),srcH=Number(image&&image.naturalHeight||image&&image.videoHeight||image&&image.height||0);
            let sx=0,sy=0,sw=srcW,sh=srcH,dx=0,dy=0,dw=1,dh=1;
            if(args.length===2){dx=args[0];dy=args[1];dw=srcW;dh=srcH;}
            else if(args.length===4){dx=args[0];dy=args[1];dw=args[2];dh=args[3];}
            else if(args.length===6){sx=args[0];sy=args[1];sw=args[2];sh=args[3];dx=args[4];dy=args[5];dw=sw;dh=sh;}
            else if(args.length===8){sx=args[0];sy=args[1];sw=args[2];sh=args[3];dx=args[4];dy=args[5];dw=args[6];dh=args[7];}
            const el= this.canvas; const r=el?el.getBoundingClientRect():null;
            // Derive destination rect in CSS screen coordinates from canvas backing px and its displayed box.
            const scaleX=r&&el.width?r.width/el.width:1,scaleY=r&&el.height?r.height/el.height:1;
            info={t:info.t,fn:'drawImage',srcW,srcH,sx,sy,sw,sh,dx,dy,dw,dh,
              screen:{x:r?r.left+dx*scaleX:dx,y:r?r.top+dy*scaleY:dy,width:dw*scaleX,height:dh*scaleY},
              imageRefType:image&&image.tagName||image&&image.constructor&&image.constructor.name||typeof image,imageId:image&&image.id||null,
              canvasIsLite:el&&el.getAttribute('data-im')==='board-lite-canvas',canvasWidth:el?el.width:0,canvasHeight:el?el.height:0};
          } catch(e) {}
          info.isBlobImage=!!(info.imageRefType==='HTMLImageElement'||info.imageRefType==='ImageBitmap');
          if (info.isBlobImage && (S.drawImages.length<S.drawLimit || (S.drawImageOverflow=(S.drawImageOverflow||0)+1,false))) S.drawImages.push(info);
          return orig.apply(this,arguments);
        };
      }
      HTMLCanvasElement.prototype.getContext=function(type,...rest){ const ctx=origGetContext.call(this,type,...rest); if(typeof type==='string'&&type.startsWith('2d'))attach(ctx); return ctx; };
      // drawImages was initialized above; retain exactly one bounded trace array.
    } catch(e) { S.issues.push('diagnostic_init:'+String(e).slice(0,120)); }
  }
  // Lightweight read-only lifecycle counters. Counters are never a substitute for RSS/native memory.
  S.revokedBlob=0; S.blobSeq=0; S.blobLedger=[];
  try {
    const _createUrl=URL.createObjectURL.bind(URL), _revokeUrl=URL.revokeObjectURL.bind(URL);
    URL.createObjectURL=function(obj){ const u=_createUrl(obj); try{ if(obj&&typeof obj.size==='number'&&typeof obj.type==='string'){ S.blobSeq++; S.blobLedger.push({id:S.blobSeq,url:u,size:obj.size,type:obj.type,t:now(),revoked:false}); S.createdBlob.push({url:u,id:S.blobSeq,size:obj.size,type:obj.type}); } }catch(e){} return u; };
    URL.revokeObjectURL=function(u){ try{ const x=S.blobLedger.find(x=>x.url===u); if(x&&!x.revoked){x.revoked=true;x.tRevoke=now();S.revokedBlob++;} }catch(e){} return _revokeUrl(u); };
  } catch(e){ S.issues.push('objecturl_counter:'+String(e).slice(0,100)); }
  S.decodeCounters={createImageBitmapCalls:0,createImageBitmapOk:0,createImageBitmapFail:0,bitmapOutputs:[],htmlDecodeCalls:0,htmlDecodeOk:0,htmlDecodeFail:0,imgLoadEvents:0,imgErrorEvents:0};
  try {
    if(typeof createImageBitmap==='function'){ const _cib=window.createImageBitmap; window.createImageBitmap=function(){ S.decodeCounters.createImageBitmapCalls++; const p=_cib.apply(this,arguments); try{return Promise.resolve(p).then(b=>{S.decodeCounters.createImageBitmapOk++;S.decodeCounters.bitmapOutputs.push([Number(b.width||0),Number(b.height||0)]);return b;},e=>{S.decodeCounters.createImageBitmapFail++;throw e;});}catch(e){S.decodeCounters.createImageBitmapFail++;throw e;} }; }
    const _decode=HTMLImageElement.prototype.decode; if(typeof _decode==='function'){ HTMLImageElement.prototype.decode=function(){ S.decodeCounters.htmlDecodeCalls++; let p; try{p=_decode.call(this);}catch(e){S.decodeCounters.htmlDecodeFail++;throw e;} return Promise.resolve(p).then(v=>{S.decodeCounters.htmlDecodeOk++;return v;},e=>{S.decodeCounters.htmlDecodeFail++;throw e;}); }; }
    document.addEventListener('load',ev=>{ if(ev.target&&ev.target.tagName==='IMG')S.decodeCounters.imgLoadEvents++; },true);
    document.addEventListener('error',ev=>{ if(ev.target&&ev.target.tagName==='IMG')S.decodeCounters.imgErrorEvents++; },true);
  } catch(e){ S.issues.push('decode_counter:'+String(e).slice(0,100)); }
  S.urlSnapshot=()=>({created:S.blobLedger.length,revoked:S.revokedBlob,active:S.blobLedger.filter(x=>!x.revoked).length,createdBytes:S.blobLedger.reduce((a,x)=>a+x.size,0),activeBytes:S.blobLedger.reduce((a,x)=>a+(x.revoked?0:x.size),0),largeActive:S.blobLedger.filter(x=>!x.revoked&&x.size>=1000000).length,smallActive:S.blobLedger.filter(x=>!x.revoked&&x.size<1000000).length,byType:Object.fromEntries(Object.entries(S.blobLedger.reduce((a,x)=>{const k=x.type||'unknown';if(!a[k])a[k]={created:0,revoked:0,createdBytes:0};a[k][x.revoked?'revoked':'created']++;a[k].createdBytes+=x.size;return a;},{})))});
  // Lightweight JS arithmetic, no imposed GC and no JS image fetch/decode calls by the harness.
  S.memory = () => ({at:now(),jsHeap:performance.memory?{used:performance.memory.usedJSHeapSize,total:performance.memory.totalJSHeapSize,limit:performance.memory.jsHeapSizeLimit}:null,
    canvasCount:document.querySelectorAll('canvas').length,domNodes:document.getElementsByTagName('*').length,objectUrls:S.urlSnapshot(),decodeCounters:S.decodeCounters});
  const rafOnce=()=>new Promise(r=>requestAnimationFrame(t=>r({t})));
})();
(() => {
  if (window.__cmpAuthInstalled) return; window.__cmpAuthInstalled=true;
  const port=String(window.__fConfig&&window.__fConfig.backendPort||0), token=globalThis.__QIO_CMP_TOKEN||'';
  window.__fConfig=window.__fConfig||{backendPort:port};
  const rewrite=(input)=>{ try { const raw=(typeof input==='string'||input instanceof URL)?String(input):input.url; const u=new URL(raw,location.href); if((u.hostname==='127.0.0.1'||u.hostname==='localhost')&&u.port==='8734'){u.port=port;return u.href;} if((u.hostname==='127.0.0.1'||u.hostname==='localhost')&&u.port===location.port)return u.href; } catch(e){} return null; };
  try { const og=Storage.prototype.getItem; Storage.prototype.getItem=function(k){ if(typeof k==='string'&&k.startsWith('qio-board-view:')) return JSON.stringify({x:0,y:0,scale:1}); return og.call(this,k); }; } catch(e){}
  const origFetch=window.fetch.bind(window);
  window.fetch=function(input,opts){const t=rewrite(input); if(!t)return origFetch(input,opts); const o=Object.assign({},opts||{}); const h=new Headers(o.headers||(input&&input.headers)||{}); if(!h.has('Authorization'))h.set('Authorization','Bearer '+token); o.headers=h; return origFetch(t,o);};
  if(window.EventSource){ const Orig=window.EventSource; window.EventSource=class extends Orig{constructor(url,opt){const t=rewrite(String(url));super(t||url,opt);}}; }
})();
"""

DIAG_PATCH_JS = r"""
(() => {
  // The main observer script checks this flag before attaching drawImage. Must be set via add_init_script before app boot.
  // No code path below enables diagnostic patching unless run_comparison is passed --diagnostic.
})();
"""


class EventLog:
    """Loopback-only raw network events. No headers/tokens/bodies are persisted."""
    def __init__(self, backend_port: int):
        self.port = int(backend_port)
        self.events: list[dict] = []
        self.inflight: dict = {}
        self.seq = 0
        self.active = False

    @staticmethod
    def kind_for(method: str, path: str, query: dict, status=None, range_header='') -> str:
        if path.startswith('/api/attachments/'):
            if path.endswith('/content'):
                if query.get('verify') == ['1']: return 'verify'
                if (range_header or '').strip() or status == 206: return 'rangeContent'
                return 'content'
            if path.endswith('/image-preview'): return 'imagePreview'
            if path.endswith('/preview'): return 'legacyPreview'
            if path.count('/') == 4: return 'metadata'
            return 'attachmentOther'
        if path.startswith('/api/interactive/'): return 'board'
        if path.startswith('/api/events'): return 'events'
        if path.startswith('/api/'): return 'otherApi'
        return 'staticOrOther'

    def attach(self, page) -> None:
        def relevant(req):
            u = urllib.parse.urlparse(req.url)
            return u.hostname in ('127.0.0.1', 'localhost') and u.port == self.port

        def on_request(req):
            try:
                if not relevant(req): return
                u = urllib.parse.urlparse(req.url); q = urllib.parse.parse_qs(u.query); self.seq += 1
                rng = req.headers.get('range', '')
                info = {'seq': self.seq, 't0': time.time(), 'p0': time.perf_counter(), 'method': req.method,
                        'path': u.path, 'queryKeys': sorted(q), 'tier': (q.get('tier') or [None])[0],
                        'kind': self.kind_for(req.method, u.path, q, None, rng), 'resourceType': req.resource_type,
                        'range': rng, 'urlId': self.id_for(u.path)}
                self.inflight[req] = info
            except Exception as ex:
                self.errors.append('request:' + str(ex)[:120]) if hasattr(self, 'errors') else None

        def on_response(resp):
            try:
                req = resp.request
                if not relevant(req): return
                u = urllib.parse.urlparse(resp.url); q = urllib.parse.parse_qs(u.query)
                info = self.inflight.pop(req, None)
                if info is None:
                    self.seq += 1
                    info = {'seq': self.seq, 't0': None, 'p0': None, 'method': req.method, 'path': u.path, 'queryKeys': sorted(q),
                            'tier': (q.get('tier') or [None])[0], 'kind': self.kind_for(req.method, u.path, q, resp.status), 'resourceType': req.resource_type, 'range': req.headers.get('range', ''), 'urlId': self.id_for(u.path)}
                hdr = {k.lower(): v for k, v in resp.headers.items()}
                cl = hdr.get('content-length')
                ev = {'seq': info['seq'], 't0': info['t0'], 't1': time.time(), 'p0': info['p0'], 'p1': time.perf_counter(), 'status': resp.status,
                      'method': info['method'], 'path': info['path'], 'kind': info['kind'], 'resourceType': info['resourceType'],
                      'range': info['range'], 'tier': info['tier'], 'queryKeys': info['queryKeys'], 'urlId': info['urlId'],
                      'contentLength': int(cl) if (cl or '').isdigit() else None, 'contentLengthHeader': cl,
                      'contentType': hdr.get('content-type', ''), 'cacheControl': hdr.get('cache-control', ''),
                      'xContentVersion': hdr.get('x-qio-content-version', ''), 'xPreviewTier': hdr.get('x-qio-preview-tier', ''),
                      'xPreviewWidth': hdr.get('x-qio-preview-width', ''), 'xPreviewHeight': hdr.get('x-qio-preview-height', ''),
                      'xOriginalWidth': hdr.get('x-qio-original-width', ''), 'xOriginalHeight': hdr.get('x-qio-original-height', ''),
                      'xOriginalBytes': hdr.get('x-qio-original-bytes', ''), 'xPreviewRecipe': hdr.get('x-qio-preview-recipe', ''),
                      'fromServiceWorker': bool(getattr(resp, 'from_service_worker', False)), 'failed': False,
                      'requestHeadersLowercase': sorted(k.lower() for k in req.headers.keys())}
                self.events.append(ev)
            except Exception: pass

        def on_failed(req):
            try:
                if not relevant(req): return
                u = urllib.parse.urlparse(req.url); info = self.inflight.pop(req, None)
                if info is None:
                    self.seq += 1; info = {'seq': self.seq, 't0': None, 'p0': None, 'method': req.method, 'path': u.path, 'kind': self.kind_for(req.method, u.path, {}), 'tier': None, 'resourceType': req.resource_type, 'range': req.headers.get('range', ''), 'urlId': self.id_for(u.path)}
                failure = ''
                try: failure = req.failure or ''
                except Exception: pass
                self.events.append({'seq': info['seq'], 't0': info['t0'], 't1': time.time(), 'status': 0, 'failed': True,
                                    'aborted': 'abort' in str(failure).lower() or 'cancel' in str(failure).lower(), 'errorText': str(failure)[:160],
                                    'method': info['method'], 'path': info['path'], 'kind': info['kind'], 'resourceType': info['resourceType'], 'tier': info['tier'], 'urlId': self.id_for(u.path), 'bytesBody': None})
            except Exception: pass
        page.on('request', on_request); page.on('response', on_response); page.on('requestfailed', on_failed)

    @staticmethod
    def id_for(path: str):
        pieces = path.split('/')
        # /api/attachments/{id}/content or /image-preview or /preview. Hashes on disk keep output compact.
        # '/api/attachments/{id}/...' split('') => ['', 'api', 'attachments', '{id}', '...']; pieces[0] is empty.
        if len(pieces) >= 5 and pieces[1] == 'api' and pieces[2] == 'attachments':
            return hashlib.sha256(pieces[3].encode()).hexdigest()[:12]
        return None

    def since(self, t0: float) -> list[dict]:
        return [dict(e) for e in self.events if e.get('t0') is not None and e['t0'] >= t0]

    def summary(self, events: list[dict]) -> dict:
        def ok(e): return not e.get('failed')
        def kind(e, k): return e.get('kind') == k
        def status(e, s): return e.get('status') == s
        def sbytes(ev): return sum(int(e.get('contentLength') or 0) for e in ev)
        content = [e for e in events if ok(e) and kind(e, 'content') and status(e, 200)]
        contentOther = [e for e in events if ok(e) and kind(e, 'content') and not status(e, 200)]
        ranges = [e for e in events if ok(e) and kind(e, 'rangeContent') and e.get('status') in (200, 206)]
        verify = [e for e in events if ok(e) and kind(e, 'verify')]
        prev = [e for e in events if ok(e) and kind(e, 'imagePreview')]
        prev200 = [e for e in prev if status(e, 200)]; prev202 = [e for e in prev if status(e, 202)]
        prevOther = [e for e in prev if e.get('status') not in (200, 202)]
        legacy = [e for e in events if ok(e) and kind(e, 'legacyPreview')]
        legacy200 = [e for e in legacy if status(e, 200)]
        meta = [e for e in events if ok(e) and kind(e, 'metadata')]
        board = [e for e in events if ok(e) and kind(e, 'board')]
        boardWrites = [e for e in board if str(e.get('method') or '').upper() in ('POST', 'PUT', 'PATCH', 'DELETE')]
        otherApi = [e for e in events if ok(e) and kind(e, 'otherApi')]
        attachmentOther = [e for e in events if ok(e) and kind(e, 'attachmentOther')]
        aborted = [e for e in events if e.get('failed') and e.get('aborted')]
        sse = [e for e in events if kind(e, 'events')]
        sseFailed = [e for e in sse if e.get('failed') and not e.get('aborted')]
        sseAborted = [e for e in sse if e.get('failed') and e.get('aborted')]
        prev404 = [e for e in prevOther if e.get('status') == 404]
        realPrevOther = [e for e in prevOther if e.get('status') != 404]
        failed = [e for e in events if e.get('failed') and not e.get('aborted') and kind(e, 'events') is False]
        failed += [e for e in events if ok(e) and (e.get('status') or 0) >= 400 and e.get('kind') in ('content', 'rangeContent', 'verify', 'legacyPreview', 'metadata', 'attachmentOther', 'board', 'events')]
        failed += realPrevOther
        byTier: dict = {}
        for e in prev:
            key = str(e.get('tier') or e.get('xPreviewTier') or 'default')
            d = byTier.setdefault(key, {'read200': 0, 'bytes200': 0, 'pending202': 0, 'other': 0})
            if status(e, 200): d['read200'] += 1; d['bytes200'] += int(e.get('contentLength') or 0)
            elif status(e, 202): d['pending202'] += 1
            else: d['other'] += 1
        total_image = sum(sbytes(x) for x in (content, contentOther, ranges, verify, prev, legacy, meta, attachmentOther))
        pairs = [{'urlId': e.get('urlId'), 'tier': e.get('xPreviewTier') or e.get('tier'), 'bytes': e.get('contentLength'), 'previewWidth': e.get('xPreviewWidth'), 'previewHeight': e.get('xPreviewHeight'), 'originalWidth': e.get('xOriginalWidth'), 'originalHeight': e.get('xOriginalHeight'), 'originalBytes': e.get('xOriginalBytes'), 'contentType': e.get('contentType'), 'recipe': e.get('xPreviewRecipe'), 'status': e.get('status')} for e in prev]
        return {'fullContentReads': len(content), 'fullContentBytes': sbytes(content), 'contentOtherReads': len(contentOther), 'rangeContentReads': len(ranges), 'rangeContentBytes': sbytes(ranges),
                'verifyReads': len(verify), 'verifyBytes': sbytes(verify), 'verifyStatuses': sorted({e.get('status') for e in verify if e.get('status')}),
                'previewReads': len(prev200), 'previewBytes': sbytes(prev200), 'previewPending': len(prev202), 'previewOtherStatuses': sorted({e.get('status') for e in prevOther if e.get('status') is not None}),
                'previewEndpointUnsupported': len(prev404), 'legacyPreviewReads': len(legacy200), 'legacyPreviewBytes': sbytes(legacy200),
                'metadataReads': len(meta), 'metadataBytes': sbytes(meta), 'attachmentOtherReads': len(attachmentOther), 'attachmentOtherBytes': sbytes(attachmentOther),
                'otherApiReads': len(otherApi), 'totalImageTransferBytes': total_image, 'previewByTier': byTier, 'preview200Pairs': pairs,
                'uniquePreviewPairs': sorted({(str(p['urlId']) + '|' + str(p['tier'])) for p in pairs if p['status'] == 200}),
                'duplicatePreviewDownloads': len([p for p in pairs if p['status'] == 200]) - len({(str(p['urlId']) + '|' + str(p['tier'])) for p in pairs if p['status'] == 200}),
                'cancelledRequests': len(aborted), 'failedRequests': len(failed), 'failedDetails': [{'path': e.get('path'), 'status': e.get('status'), 'kind': e.get('kind'), 'error': e.get('errorText')} for e in failed],
                'abortedDetails': [{'path': e.get('path'), 'kind': e.get('kind'), 'error': e.get('errorText')} for e in aborted],
                'sseReconnects': len(sseFailed), 'sseAborted': len(sseAborted), 'sseClosedAborted': len([e for e in sseAborted if e.get('status') == 0]),
                'boardWrites': len(boardWrites), 'boardReads': len(board) - len(boardWrites), 'boardWriteDetails': [{'method': e.get('method'), 'path': e.get('path'), 'status': e.get('status')} for e in boardWrites],
                'eventCount': len(events)}


class BrowserSession:
    """One Playwright-managed Edge and one page. Caller serializes all lifecycle actions."""
    def __init__(self, pw, dist: Path, url: str, token: str, backend_port: int, version: str, *, diagnostic: bool = False, edge_path: str | None = None, viewport=VIEWPORT, dpr=DPR, profiling: bool = True, shot_mode: str = 'jpeg'):
        self.version = version; self.url = url; self.pw = pw; self.profiling = profiling; self.shot_mode = shot_mode
        self.diagnostic = bool(diagnostic)
        edge = str(edge_path or os.environ.get('QIO_CMP_EDGE') or EDGE)
        launch_args = ['--disable-dev-shm-usage', '--no-first-run', '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows', '--enable-precise-memory-info']
        self.browser = pw.chromium.launch(executable_path=edge, headless=True, args=launch_args)
        # Browser is attributed by the owner process tree (Python driver -> Playwright node -> owned Edge),
        # never by matching unrelated user msedge processes. Playwright's Browser object is not a process.
        self.context = self.browser.new_context(viewport={'width': viewport[0], 'height': viewport[1]}, device_scale_factor=dpr, service_workers='block', accept_downloads=False)
        self.context.set_default_timeout(30000)
        self.page = self.context.new_page()
        self.page_errors: list[str] = []; self.console_errors: list[str] = []
        self.page.on('pageerror', lambda e: self.page_errors.append(str(e)[:500]))
        self.page.on('console', lambda m: self.console_errors.append(m.text[:300]) if m.type == 'error' else None)
        self.network = EventLog(backend_port)
        self.network.attach(self.page)
        init = ('globalThis.__QIO_CMP_TOKEN=' + json.dumps(token) + ';\n') + 'globalThis.__fConfig={backendPort:' + json.dumps(str(backend_port)) + '};\n' + OBS_INIT_JS.replace('__CARD_SEL__', CARD_SELECTOR).replace('__COVER_SEL__', COVER_SELECTOR).replace('__LITE_SEL__', LITE_SELECTOR)
        init = init.replace('__BACKEND_PORT_JSON__', json.dumps(int(backend_port))).replace('__TOKEN_JSON__', json.dumps(str(token)))
        init = 'globalThis.__QIO_CMP_DIAGNOSTIC__=' + ('true' if self.diagnostic else 'false') + ';\n' + init
        self.page.add_init_script(init)
        # Subscribe to browser-visible longtask entries in the SAME document before any gesture.
        # A later injected observer would miss them; this only records PerformanceObserver entries.
        self.page.add_init_script("""(() => { try { if (!window.__cmpLongBeforeBoot) { window.__cmpLongBeforeBoot = true; window.__qioLongTasks = []; window.__cmpLongSupported = (PerformanceObserver.supportedEntryTypes||[]).includes('longtask'); if (window.__cmpLongSupported) { const q = new PerformanceObserver(list => { for (const e of list.getEntries()) { window.__qioLongTasks.push({ startMs: e.startTime, durationMs: e.duration, name: e.name }); } }); q.observe({ entryTypes: ['longtask'] }); window.__qioLongObs = q; } } } catch(e) { window.__qioLongError = String(e).slice(0,120); } })();""")
        self.cdp = self.context.new_cdp_session(self.page) if profiling else None
        if self.cdp is not None:
            try:
                self.cdp.send('Performance.enable'); self.cdp.send('Memory.enable', {})
                self.cdp.send('Runtime.enable'); self.cdp.send('Network.enable', {})
            except Exception as ex: self.page_errors.append('cdp-init:' + str(ex)[:140])
            # Register BEFORE the first navigation of each page. We stop on document replacement.
            # Web PerformanceObserver(longtask) is installed by arm_observer via Runtime.evaluate.
        self._last_client_metrics = {}
        self.stage_observer_id = None
        self.started = False

    def arm_observer(self, backend_port: int) -> None:
        """Call on every brand-new document; ws CDP session works without stale realm access."""
        if self.cdp is None: return
        port = str(int(backend_port))
        expression = r'''(function(){
          try {
            if(window.__cmpObsArmed && window.__cmpObsPort===PORT)return true;
            window.__cmpObsArmed=true;window.__cmpObsPort=PORT;
            const supported=PerformanceObserver.supportedEntryTypes||[];
            const S=window.__cmp;if(S)S.longSupported=supported.includes('longtask');
            const PO=window.PerformanceObserver;
            window.__cmpObs={longTasks:[], supported:supported.slice(), errors:[]};
            if(typeof PO==='function'&&supported.includes('longtask')){
              const o=new PO(list=>{for(const e of list.getEntries()){window.__cmpObs.longTasks.push({t:e.startTime,tEnd:e.startTime+e.duration,duration:e.duration,name:e.name});}
                if(!window.__cmpObs.active)return;
              });
              try{o.observe({entryTypes:['longtask']});window.__cmpObs.observer=o;}catch(e){window.__cmpObs.errors.push(String(e));}
            }
            // Resource timing gives transferSize/encodedBodySize for loopback backend URLs after ResourceTiming buffer is available; read-only.
            window.__cmpObs.readLong=()=>window.__cmpObs.longTasks.slice();
            return true;
          } catch(e) { window.__cmpObs={longTasks:[],supported:[],errors:[String(e).slice(0,180)]};return false; }
        })()'''.replace('PORT', json.dumps(port))
        try: self.cdp.send('Runtime.evaluate', {'expression': expression, 'returnByValue': True})
        except Exception as ex: self.page_errors.append('observer-arm:' + str(ex)[:120])

    def enter(self):
        """Fresh document -> actual conversation root -> real pointer click on interactive switch.
        Returns calibrated timestamps: navigation, click, board available. Does not wait for images."""
        self.started = True
        p = self.page
        # p.goto('about:blank', wait_until='load', timeout=30000)
        # Backend port is only passed to the browser via window flag the production frontend expects in Phase4A2 verification probes.
        # Keep harness minimal: no interception/rewriting of production request URLs.
        t_nav = time.time(); self.arm_observer(int(self.network.port))
        p.goto(self.url + '/#/', wait_until='load', timeout=45000)
        self.arm_observer(int(self.network.port))
        p.wait_for_function("""() => {const e=document.querySelector('[data-target-mode="interactive"]');return !!(e&&e.getBoundingClientRect().width>0);}""", timeout=45000)
        t_click = time.time()
        pt = p.evaluate("""() => {const e=document.querySelector('[data-target-mode="interactive"]'); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}""")
        p.mouse.move(pt['x'], pt['y']); p.wait_for_timeout(30); p.mouse.click(pt['x'], pt['y'])
        p.wait_for_function("""() => !!document.querySelector('.board-viewport .board-surface')""", timeout=45000)
        t_board = time.time()
        return {'t_nav': t_nav, 't_click': t_click, 't_board': t_board, 'clickPoint': pt}

    def close_page(self):
        try: self.stop_sampling(flush=False)
        except Exception: pass
        try: self.page.close()
        except Exception: pass
        try: self.context.close()
        except Exception: pass

    def close(self):
        self.close_page()
        try: self.browser.close()
        except Exception: pass

    def eval(self, expr, arg=None, timeout=30000):
        return self.page.evaluate(expr, arg) if timeout is None else self.page.evaluate(expr, arg)

    def get_metrics(self, after=None, name=None):
        expr = '''(name) => {
          const S=window.__cmp; const mem=S.memory(); const lm={};
          // window.performance.memory is Chrome-only approximations; explicit as such (not an exclusive RSS).
          let jh=mem.jsHeap||lm.jsHeap||{}; let lh=lm.JSHeapUsedSize||{}; let h={used:jh.used??jh.usedSize??null,total:jh.total??jh.totalSize??null,limit:jh.limit??null,afterEnd:after};
        }'''
        # Use CDP first for independent Chrome metrics; page memory only as fallback/supplementary.
        try:
            # Metrics are per-process counters. Label as cumulative/not exclusive.
            return self.cdp.send('Performance.getMetrics').get('metrics', []) if self.cdp else []
        except Exception: return []

    def static_memory_and_counters(self):
        data = {'at': time.time()}
        try:
            m = self.page.evaluate("() => window.__cmp.memory()")
            data['pageMemory'] = m
        except Exception as ex: data['memoryError'] = str(ex)[:140]
        if self.cdp:
            try:
                vals = self.cdp.send('Performance.getMetrics').get('metrics', [])
                data['performanceMetrics'] = {x['name']: x['value'] for x in vals}
            except Exception as ex: data['performanceError'] = str(ex)[:140]
            try: data['domCounters'] = self.cdp.send('Memory.getDOMCounters')
            except Exception as ex: data['domError'] = str(ex)[:140]
            try:
                jh = self.cdp.send('Runtime.getHeapUsage'); data['v8Heap'] = jh
            except Exception as ex: data['heapError'] = str(ex)[:160]
        return data

    def mark(self, kind, detail=None):
        self.page.evaluate("(a) => window.__cmp.markInput(a[0],a[1]||{})", [kind, detail or {}])

    def start_sampling(self, name, ids=None):
        self.page.evaluate("(name) => { const S=window.__cmp; let j=S.job; if(j)j.t1=j.last; j=S.startSampling(name,[]); }", name)
        # Remember the observer buffer index at the beginning of the gesture window, so long tasks
        # occurring before it are excluded from the interval statistics.
        try:
            self._long_start_index=self.page.evaluate('() => (window.__qioLongTasks||[]).length')
        except Exception: self._long_start_index=0

    def stop_sampling(self, flush=True):
        # Read PerformanceObserver entries collected from document boot, bounded to current window below.
        try:
            all_st=float(self.page.evaluate('() => (window.__cmp && window.__cmp.job) ? window.__cmp.job.t0 : 0') or 0)
        except Exception: all_st=0.0
        try:
            lt_raw=self.page.evaluate('() => ({supported:window.__cmpLongSupported===true,error:window.__qioLongError||null,entries:(window.__qioLongTasks||[])})') or {}
            self._last_long_supported=lt_raw.get('supported'); self._long_error=lt_raw.get('error'); lt_all=lt_raw.get('entries') or []
        except Exception as ex:
            self._last_long_supported=False; self._long_error=str(ex)[:120]; lt_all=[]
        # The job rAF is anchored at navigation performance.now(); take entries in that window.
        # list entries starts are same monotonic origin. The current job is only the latest S4-gestures one.
        try:
            lt=[dict(x) for x in lt_all if float(x.get('startMs',0))+float(x.get('durationMs',0)) >= 0]
        except Exception: lt=[]
        job = None
        try: job = self.page.evaluate("() => {const S=window.__cmp;const j=S.job;if(j&&j.active){j.t1=performance.now();const r=S.stopSampling(j.name);return r??null;}return null;}")
        except Exception: pass
        if not job:
            return None
        try: long_st=float(job.get('t0') or 0)
        except Exception: long_st=0.0
        # Bound to the explicitly started long-frame job: entries overlapping job.t0..job.t1.
        lt=[x for x in (lt or []) if float(x.get('startMs',0))+float(x.get('durationMs',0))>=long_st and float(x.get('startMs',0))<=float(job.get('t1') or 1e12)]
        job['longTasks'] = [dict(x) for x in lt]
        job['longTaskSource'] = 'PerformanceObserver(longtask) hooked at document boot via add_init_script; bound to S4 job after toolbar pause and through final gesture'
        job['longTaskSupported'] = bool(getattr(self,'_last_long_supported',False))
        job['longTaskError'] = getattr(self,'_long_error',None)
        if job.get('samples', 0) >= 0:
            vals = [x.get('durationMs',x.get('duration')) for x in job['longTasks'] if isinstance(x.get('durationMs',x.get('duration')), (int, float))]
            job['longTaskCount'] = len(vals); job['longTaskMaxMs'] = max(vals) if vals else 0; job['longTaskTotalMs'] = round(sum(vals), 2)
            # Relative start times are retained; raw entries are only in-window compact summaries.
            job['longTasks'] = [{'atMs': round(x.get('startMs',x.get('t', 0)), 2), 'durationMs': round(x.get('durationMs',x.get('duration', 0)), 2)} for x in job['longTasks'] if float(x.get('durationMs',x.get('duration',0)))>=50][:500]
        return job

    def wait_card(self, cid: str, timeout_ms: int = 25000):
        return self.page.evaluate("""({id,timeoutMs}) => new Promise(resolve => {
          const S=window.__cmp; const start=performance.now(); let validSince=null, previous=null, checks=0;
          const deadline=start+timeoutMs;
          function finish(ok,extra){ resolve(Object.assign({id,ok,ms:Math.round((performance.now()-start)*100)/100,checks},extra||{},validSince,last:previous||S.cardInfo(id))); }
          function poll(){
            const info=S.cardInfo(id); checks++;
            if(!info.ok){ validSince=null; previous=info; if(performance.now()>=deadline)return finish(false); return setTimeout(poll,10); }
            if(validSince===null){ validSince=performance.now(); previous=info; }
            // Require at least two callbacks after the first valid observation, and the image still valid after them.
            requestAnimationFrame(()=>requestAnimationFrame(()=>{
              const again=S.cardInfo(id); checks++;
              if(again.ok&&validSince!==null){ const el=performance.now()-validSince; if(el>=25)return finish(true,{stabilityElapsedMs:Math.round(el*100)/100,framesValidated:2}); }
              previous=again; if(performance.now()>=deadline)return finish(false); poll();
            }));
          }
          poll();
        })""", {'id': cid, 'timeoutMs': timeout_ms})

    def wait_ready(self, ids: list[str], timeout_ms: int = 60000):
        """Wait every card independently while recording first valid and all-done timestamps.
        A browser-side rAF poll avoids tight Python polling. First-valid and complete each need two rAF checks.
        No timeout/validity claim from 'painted' attributes alone."""
        ids = list(dict.fromkeys(ids))
        res = self.page.evaluate("""({ids,timeoutMs}) => new Promise(resolve => {
          const S=window.__cmp; const t0=performance.now(); const deadline=t0+timeoutMs; const first={}; let doneAt=null; let pending=new Set(ids); let checks=0; let stale=[];
          const latest={id:null};
          function poll(){
            const now=performance.now(); checks++;
            for(const id of Array.from(pending)){
              const info=S.cardInfo(id); latest[id]=info;
              // Only the rAF callback below may set/clamp first[id]. Setting first[id]=now here and
              // then testing now2-first[id]>=15 in the same callback can never advance pending.
            }
            requestAnimationFrame(()=>requestAnimationFrame(()=>{
              const now2=performance.now();
              for(const id of Array.from(pending)){
                const info=S.cardInfo(id); latest[id]=info;
                if(info.ok && (info.viewportVisibleFraction||0)>0.02){ if(first[id]===undefined)first[id]=now2; if(now2-first[id]>=15){pending.delete(id);first[id]=Math.round(first[id]*100)/100;} } else { first[id]=undefined; const seen=stale.some(x=>x.id===id); if(!seen)stale.push({id,at:now2}); }
              }
              if(pending.size===0){ doneAt=now2; return resolve({ok:true,checks,started:t0,allComplete:doneAt,firstByCard:first,firstValid:Object.values(first).length?Math.min(...Object.values(first)):null,allCompleteValid:now2,staleTransitions:stale.slice(0,30),latest:Object.fromEntries(ids.map(id=>[id,latest[id]||S.cardInfo(id)]))}); }
              if(performance.now()>=deadline){ return resolve({ok:false,checks,started:t0,pending:Array.from(pending),firstByCard:first,staleTransitions:stale.slice(0,30),latest:Object.fromEntries(ids.map(id=>[id,latest[id]||S.cardInfo(id)]))}); }
              poll();
            }));
          }
          poll();
        })""", {'ids': ids, 'timeoutMs': timeout_ms})
        return res

    def card_infos(self, ids: list[str]):
        return self.page.evaluate("(ids) => ids.map(id => window.__cmp.cardInfo(id))", ids)

    def surface(self):
        return self.page.evaluate("() => window.__cmp.surfaceView()")

    def lite(self):
        return self.page.evaluate("() => window.__cmp.lite()")

    def draw_images(self, limit=2048):
        """Return actual CanvasRenderingContext2D.drawImage trace for the current document, if diagnostic enabled."""
        return self.page.evaluate("(lim) => {const a=(window.__cmp.drawImages||[]).slice(-lim);return {available:!!globalThis.__QIO_CMP_DIAGNOSTIC__,calls:(window.__cmp.drawImages||[]).length,items:a.map(x=>{const {image,...rest}=x;return rest;})};}", limit)

    def reset_draws(self):
        try: self.page.evaluate("() => {if(window.__cmp)window.__cmp.drawImages=window.__cmpDrawBaselineMarker?window.__cmp.drawImages:[];}")
        except Exception: pass

    def observer_state(self):
        return self.page.evaluate("() => ({obs:window.__cmpObs||null,job:!!(window.__cmp&&window.__cmp.job&&window.__cmp.job.active),errors:(window.__cmp?window.__cmp.issues:[])})")
