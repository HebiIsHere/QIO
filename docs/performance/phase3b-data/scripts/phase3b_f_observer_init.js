((token) => {
  if (window.__fTransport === token) return;
  window.__fTransport = token;
  window.__fLog = {requests:[], failures:[], external:[]};
  const orig = window.fetch.bind(window);
  window.fetch = async function(input, opts) {
    const url = typeof input === 'string' ? input : (input && input.url) || String(input);
    let u; try { u = new URL(url, location.href); } catch(e) { return orig(input, opts); }
    // R6 port isolation: the isolated backend may run on an agent-specific loopback port (8738/8746/...).
    // Any loopback fetch is the test backend (same-origin is the static production server); never hardcode 8734.
    const port = String((window.__fConfig && window.__fConfig.backendPort) || '__BACKEND_PORT__' || '8738');
    const same = u.hostname === '127.0.0.1' && u.port === port;
    if (same) {
      const o = Object.assign({}, opts || {});
      const h = new Headers(o.headers || {});
      if (!h.has('Authorization')) h.set('Authorization', 'Bearer ' + token);
      o.headers = h;
      const rec = {t0:performance.now(), method:(o.method || 'GET').toUpperCase(), path:u.pathname, kind:'pending'};
      window.__fLog.requests.push(rec);
      if (window.__fLog.requests.length > 1500) window.__fLog.requests.splice(0, 500);
      try { const r = await orig(input, o); rec.t1=performance.now(); rec.status=r.status; rec.kind='response'; return r; }
      catch(e) { rec.t1=performance.now(); rec.kind='error'; rec.error=String(e); window.__fLog.failures.push(rec); throw e; }
    }
    if (u.origin !== location.origin) { window.__fLog.external.push({t0:performance.now(), url:u.href}); throw new TypeError('AgentF blocked non-local fetch: '+u.origin); }
    return orig(input, opts);
  };
  window.__fCanvas = {active:false, operations:[], clears:0, paintSeq:0};
  const instrument = (name) => {
    const orig = CanvasRenderingContext2D.prototype[name];
    if (!orig || orig.__fInstrumented) return;
    const wrapped = function(...args) {
      if (window.__fCanvas.active) {
        const c = window.__fCanvas;
        if (name === 'clearRect') { c.clears++; c.paintSeq++; }
        else if (['fillRect','strokeRect','fill','stroke','drawImage','fillText','strokeText'].includes(name)) {
          if (c.operations.length < 200000) c.operations.push({m:name, seq:c.paintSeq, t:performance.now(), canvas: this.canvas && this.canvas.getAttribute('data-im'), cw:this.canvas && this.canvas.width, ch:this.canvas && this.canvas.height, style:(name === 'fill' || name === 'fillRect' || name === 'fillText') ? String(this.fillStyle).slice(0,120) : String(this.strokeStyle).slice(0,120), args:args.length});
        }
      }
      return orig.apply(this, args);
    };
    wrapped.__fInstrumented = true; CanvasRenderingContext2D.prototype[name] = wrapped;
  };
  ['clearRect','fillRect','strokeRect','fill','stroke','drawImage','fillText','strokeText'].forEach(instrument);
})("__TOKEN__");