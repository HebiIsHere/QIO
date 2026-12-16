() => {
  const vp = document.querySelector('.board-viewport');
  const surface = document.querySelector('.board-surface');
  if (!vp || !surface) return {ok:false, hasViewport:!!vp, hasSurface:!!surface};
  const vr = vp.getBoundingClientRect(); const sr = surface.getBoundingClientRect();
  const transform = getComputedStyle(surface).transform;
  const cardEls = [...document.querySelectorAll('[data-im="card"][data-card-id]')];
  const full = cardEls.map(e => { const r=e.getBoundingClientRect(); return {id:e.getAttribute('data-card-id'), x:r.x,y:r.y,w:r.width,h:r.height}; });
  const groupEls = [...document.querySelectorAll('[data-im="group"][data-group-id]')].map(e=>{const r=e.getBoundingClientRect(); return {id:e.getAttribute('data-group-id'), x:r.x,y:r.y,w:r.width,h:r.height};});
  const linkEls = [...document.querySelectorAll('g[data-link-id]')].map(e=>e.getAttribute('data-link-id'));
  const lite = [...document.querySelectorAll('canvas[data-im="board-lite-canvas"]')];
  const liteInfo = lite.map(c=>{const r=c.getBoundingClientRect(); return {id:'board-lite-canvas', x:r.x,y:r.y,w:r.width,h:r.height,backingW:c.width,backingH:c.height,cssW:r.width,cssH:r.height,ariaHidden:c.getAttribute('aria-hidden'),pe:getComputedStyle(c).pointerEvents,ds:Object.assign({},c.dataset)};});
  return {ok:true, at:performance.now(), dpr:devicePixelRatio, viewport:{x:vr.x,y:vr.y,w:vr.width,h:vr.height}, surface:{x:sr.x,y:sr.y,w:sr.width,h:sr.height}, transform,
    fullCards:full, groups:groupEls, linkIds:linkEls, lite:liteInfo, nodes:document.querySelectorAll('*').length,
    entry:{scripts:[...document.scripts].map(s=>s.src), hrefs:[...document.querySelectorAll('link')].map(l=>l.href), title:document.title},
    dialogs:[...document.querySelectorAll('[role="dialog"]')].map(x=>x.getAttribute('aria-label')||x.className).slice(0,8)};
}