"""Offline S1 pan checks. No browser, services, or application code."""
import json
import subprocess
import closeout_r4_t6_lean as lean

js = r"""
const assert=require('node:assert/strict');
const listeners={}, scope={boardId:'B',topicId:'T'};
let tx=0, inert=false, blocked=false, width=1600, parsed=true;
const sf={style:{}, getBoundingClientRect:()=>({left:tx,top:0,width:0,height:0})};
const vp={nodeType:1,tagName:'DIV',className:'board-viewport',getAttribute:()=>null,
  querySelector:()=>sf,closest:s=>s==='.board-viewport'?vp:s==='[inert]'?null:blocked?vp:null,
  getBoundingClientRect:()=>({left:0,top:0,right:width,bottom:900,width,height:900,toJSON:()=>({width,height:900})})};
const stage={getAttribute:s=>s==='data-board-id'?'B':'T',hasAttribute:()=>inert,querySelector:()=>vp};
global.window={performance,addEventListener:(s,fn)=>listeners[s]=fn};
global.document={querySelector:()=>stage,querySelectorAll:()=>[],elementFromPoint:()=>vp};
global.getComputedStyle=()=>({transform:parsed?'matrix(1,0,0,1,'+tx+',0)':'none'});
global.MutationObserver=class { observe(){} };
__OBS__;
const O=window.__R4_OBS, find=__FIND__;
assert.equal(find(scope).ok,true);
assert.equal(find(scope).checks.positiveSurface,false);
assert.equal(find({...scope,boardId:'C'}).ok,false);
assert.equal(find({...scope,topicId:'U'}).ok,false);
width=0; assert.equal(find(scope).ok,false); width=1600;
inert=true; assert.equal(find(scope).ok,false); inert=false;
blocked=true; assert.equal(find(scope).ok,false); blocked=false;
parsed=false; assert.equal(find(scope).ok,false); parsed=true;
O.panOrigin=find(scope).view; O.activeMode='pan'; O.captureInput=true; O.panArmedAt=performance.now();
function move(x){ tx=x; O.considerView('mutation'); }
function event(s,x,isTrusted=true){ listeners[s]({clientX:x,clientY:450,button:0,buttons:1,isTrusted,target:vp}); }
move(1); assert.ok(!O.firstPan); move(0);
event('pointerdown',1408,false); event('pointermove',1413,false); move(5); assert.ok(!O.firstPan); move(0);
event('pointerdown',1408); move(2); assert.ok(!O.firstPan);
event('pointermove',1413); move(-5); assert.ok(!O.firstPan);
move(5); move(40); assert.equal(O.firstPan.tx,5);
console.log(JSON.stringify([O.panOrigin,O.readView()]));
"""
origin, end = json.loads(subprocess.check_output(
    ['node','-e',js.replace('__OBS__',lean.OBS).replace('__FIND__',lean.base.FIND_BLANK_JS)],text=True))
assert lean.at_offset(origin,end,40) and lean.at_offset(end,dict(end),0)
assert not lean.at_offset(end,origin,0) and not lean.at_offset(origin,end,0)
assert not lean.at_offset(end,dict(end,topicId='U'),0)
assert not lean.at_offset(end,dict(end,scale=1.1),0)
assert lean.at_offset(origin,dict(end,tx=0),0)
print('PASS: blank viewport, scope, trusted drag, first vs final motion, persistence, restore')
