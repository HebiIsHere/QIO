(() => {
  if (window.__fLeak) return;
  const L = window.__fLeak = {listenersAdded:0,listenersRemoved:0,observersCreated:0,observersDisconnected:0,objectUrlsCreated:0,objectUrlsRevoked:0,bitmapsCreated:0,bitmapsClosed:0,domAdded:0,domRemoved:0};
  const add = EventTarget.prototype.addEventListener, rem = EventTarget.prototype.removeEventListener;
  EventTarget.prototype.addEventListener = function(type, fn, opts) { L.listenersAdded++; return add.call(this,type,fn,opts); };
  EventTarget.prototype.removeEventListener = function(type, fn, opts) { L.listenersRemoved++; return rem.call(this,type,fn,opts); };
  for (const name of ['MutationObserver','ResizeObserver','IntersectionObserver']) {
    const Orig = window[name]; if (!Orig) continue;
    const Wrapped = function(cb) { const o = new Orig(cb); L.observersCreated++; const d=o.disconnect.bind(o); o.disconnect=function(){L.observersDisconnected++; return d();}; return o; };
    Wrapped.prototype = Orig.prototype; window[name] = Wrapped;
  }
  const cu = URL.createObjectURL, ru = URL.revokeObjectURL;
  URL.createObjectURL = function(o){ L.objectUrlsCreated++; return cu.call(URL,o); };
  URL.revokeObjectURL = function(u){ L.objectUrlsRevoked++; return ru.call(URL,u); };
  if (window.createImageBitmap) { const cb=window.createImageBitmap; window.createImageBitmap=async function(...a){ const b=await cb.apply(this,a); L.bitmapsCreated++; if(b&&b.close){const c=b.close.bind(b); b.close=function(){L.bitmapsClosed++; return c();};} return b; }; }
  try { const mo=new MutationObserver(rs=>{for(const r of rs){L.domAdded+=r.addedNodes.length;L.domRemoved+=r.removedNodes.length;}}); mo.observe(document.documentElement,{childList:true,subtree:true}); } catch(e) {}
})();