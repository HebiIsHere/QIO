(args) => {
  const c = document.querySelector('canvas[data-im="board-lite-canvas"]');
  if (!c) return {available:false};
  const ctx = c.getContext('2d');
  if (!ctx) return {available:true, context:false};
  const r=c.getBoundingClientRect(); const sx=c.width/r.width || 1, sy=c.height/r.height || 1;
  let image;
  try { image=ctx.getImageData(0,0,c.width,c.height); } catch(e) { return {available:true,error:String(e)}; }
  const data=image.data; let nonzero=0, opaque=0; const colors={};
  for(let i=0;i<data.length;i+=4){ if(data[i+3]>0){ nonzero++; const k=(data[i]>>4)+','+(data[i+1]>>4)+','+(data[i+2]>>4)+','+(data[i+3]>>4); colors[k]=(colors[k]||0)+1; } if(data[i+3]===255) opaque++; }
  return {available:true, width:c.width, height:c.height, cssW:r.width,cssH:r.height, at:performance.now(), nonzeroPixels:nonzero, opaquePixels:opaque, uniqueQuantizedColors:Object.keys(colors).length, colorsTop:Object.entries(colors).sort((a,b)=>b[1]-a[1]).slice(0,12), sampled:true};
}