(args) => {
  const c = document.querySelector('canvas[data-im="board-lite-canvas"]');
  if (!c) return {available:false, paintedIds:[], evidence:'no-lite-canvas'};
  const ctx = c.getContext('2d'); if (!ctx) return {available:true, paintedIds:[], evidence:'no-context'};
  const cr = c.getBoundingClientRect(); const vp = args.viewport; const tr = args.transform; const s = tr.scale;
  let img; try { img = ctx.getImageData(0,0,c.width,c.height); } catch(e) { return {available:true, error:String(e), paintedIds:[], evidence:'getImageData-failed'}; }
  const data=img.data; const sx=c.width/cr.width, sy=c.height/cr.height;
  const painted=[]; const stats=[];
  for (const card of args.cards) {
    const left = vp.x + tr.tx + card.x*s; const top = vp.y + tr.ty + card.y*s;
    const right = left + card.w*s; const bottom = top + card.h*s;
    const x0 = Math.max(left, vp.x, cr.x), y0 = Math.max(top, vp.y, cr.y);
    const x1 = Math.min(right, vp.x+vp.w, cr.x+cr.width), y1 = Math.min(bottom, vp.y+vp.h, cr.y+cr.height);
    if (x1 <= x0 || y1 <= y0) continue;
    const px0 = Math.max(0, Math.floor((x0-cr.x)*sx)), px1 = Math.min(c.width, Math.ceil((x1-cr.x)*sx));
    const py0 = Math.max(0, Math.floor((y0-cr.y)*sy)), py1 = Math.min(c.height, Math.ceil((y1-cr.y)*sy));
    const area = Math.max(1,(px1-px0)*(py1-py0)); const step = Math.max(1, Math.floor(Math.sqrt(area/3000)));
    let nonzero=0, sampled=0, opaque=0;
    for (let y=py0; y<py1; y+=step) for (let x=px0; x<px1; x+=step) {
      const i=(y*c.width+x)*4; sampled++; if (data[i+3]>0) nonzero++; if (data[i+3]===255) opaque++;
    }
    if (nonzero>0) painted.push(card.id);
    if (stats.length<20) stats.push({id:card.id, sampled, nonzero, opaque, px0,py0,px1,py1});
  }
  return {available:true, paintedIds:painted, paintedCount:painted.length, evidence:'getImageData-alpha-sampling', canvas:{width:c.width,height:c.height,cssW:cr.width,cssH:cr.height}, stats};
}