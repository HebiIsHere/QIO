#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R4 limited S1 closeout measurements: 3 new opens only (one per hypothesis).

1) formal passive opening with the corrected probe, no interaction operation
2) earliest real pointer pan on a verified blank viewport point
3) earliest real pointer single click on an expected visible ordinary text card

All times for T0..T9/T6 are the same browser performance.now epoch. Python wall
and monotonic timings are only for instrumentation/runtime diagnostics, never
subtracted from browser timestamps. The fixed A1 dist/backend, S1 layout,
fixture generator/seed, viewport, DPR, real isolated backend, and attachment
target set are unchanged from the formal runner. One real browser, one page,
one backend at a time. A failed preflight launches nothing. A simple real-input
diagnostic decode check is an explicitly separate post-formal phase on the same
opened page and never contributes to opening/t6 metrics.
"""
from __future__ import annotations
import argparse, json, math, os, statistics, sys, time, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a3_harness as h
import phase4a3_runner_core as C
import resource_monitor as rm
import resource_guard as rg
import phase4a3_run as R
from playwright.sync_api import sync_playwright

ROOT = HERE.parent
RUN_DEFAULT = Path(os.environ.get("QIO_CLOSEOUT_RUN_DIR", r"D:\qio-dev\_work\qio-4a3-closeout-run"))
RESULT_DEFAULT = ROOT / "data" / "closeout"
PLANS = {1: "normal-passive", 2: "earliest-pan", 3: "earliest-select"}
TEXT_CARD = "s1-text-01"
DRAG_DX = 40.0

# Small page-side observation only. No app internals, Vue state, CSS/transform
# writes, synthetic events, internal pan calls, or product instrumentation.
R4_OBSERVER_JS = r"""(() => {
  if (window.__R4_OBS || !window.performance) return;
  const O = window.__R4_OBS = {
    installedAt: performance.now(), inputEvents: [], captureInput: false,
    attempts: [], selectionChanges: [], viewChanges: [], identityView: null,
    initialSelected: [], panArmedAt: null, activeMode: "none", eventLimit: 500
  };
  function now() { return Math.round(performance.now() * 1000) / 1000; }
  function attrOf(e, n) { try { return e && e.getAttribute ? e.getAttribute(n) : null; } catch (x) { return null; } }
  function selectedNow() {
    return [...document.querySelectorAll('article[data-im="card"].selected')].map(e => attrOf(e, 'data-card-id'));
  }
  O.initialSelected = selectedNow();
  function describe(e) {
    if (!e || !e.tagName) return null;
    const out = {tag: String(e.tagName).toLowerCase(), id: e.id || '', cls: typeof e.className === 'string' ? e.className.slice(0,120) : '', dataIm: attrOf(e,'data-im'), role: attrOf(e,'role'), card: attrOf(e,'data-card-id')};
    return out;
  }
  O.describe = describe;
  function pathOf(e, stopAt) {
    const p=[]; let x=e; let n=0;
    while(x && x.nodeType===1 && n<14) {
      p.push(describe(x));
      if (stopAt && (x === stopAt || (typeof stopAt === 'string' && x.matches && x.matches(stopAt)))) break;
      x=x.parentElement; n++;
    }
    return p;
  }
  O.pathOf = pathOf;
  function targetInfo(e) { return {tag: e && e.tagName ? String(e.tagName).toLowerCase() : '', id: e && e.id || '', cls: e && typeof e.className === 'string' ? e.className.slice(0,100) : '', dataIm: attrOf(e,'data-im'), cardId: attrOf(e,'data-card-id'), modeBtn: !!(e && e.closest && e.closest('#composer-mode-switch button.mode-btn')), trusted: (e && e.isTrustedSynthetic) || false}; }
  for (const type of ['pointermove','pointerdown','pointerup','mousedown','mouseup','click','pointercancel','keydown','beforeinput','input']) {
    window.addEventListener(type, function (ev) {
      if (!O.captureInput) return;
      if (O.inputEvents.length >= O.eventLimit) return;
      const row = {t: now(), type: type, isTrusted: ev.isTrusted === true, x: typeof ev.clientX === 'number' ? ev.clientX : null, y: typeof ev.clientY === 'number' ? ev.clientY : null, target: describe(ev.target), armedAt: O.panArmedAt};
      if (O.activeMode === 'pan') {
        row.buttons=ev.buttons;
        if (row.isTrusted && type==='pointerdown' && ev.button===0) {
          O.dragDown=row;
          O.dragMove=null;
        }
        if (row.isTrusted && type==='pointermove' && ev.buttons===1 && O.dragDown &&
            row.x>O.dragDown.x && !O.dragMove) O.dragMove=row;
        if (type==='pointercancel' || type==='pointerup') O.dragDown=null;
      }
      O.inputEvents.push(row);
    }, {capture: true, passive: true});
  }
  O.readView = function () {
    const stage = document.querySelector('[data-im="interactive-stage"]');
    const vp = stage ? (stage.querySelector('.board-viewport') || document.querySelector('.board-viewport')) : document.querySelector('.board-viewport');
    if (!vp) return {exists:false};
    const surface=vp.querySelector('.board-surface'); const vr=vp.getBoundingClientRect();
    if (!surface) return {exists:false,viewportPositive: vr.width>0 && vr.height>0, boardId: attrOf(stage,'data-board-id')};
    const sr=surface.getBoundingClientRect(), cs=getComputedStyle(surface), tr=cs.transform || '';
    let tx=0,ty=0,scale=1, parsed=false;
    const m=tr.match(/^matrix[(]([^)]+)[)]$/);
    if (m) { const a=m[1].split(',').map(Number); if (a.length>=6 && a.every(Number.isFinite)) { tx=a[4]; ty=a[5]; scale=a[0]; parsed=true; } }
    return {exists:true, t: now(), viewportPositive: vr.width>0&&vr.height>0, surfacePositive: sr.width>0&&sr.height>0,
      vp: {left: vr.left, top: vr.top, width: vr.width, height: vr.height}, surface: {left: sr.left, top: sr.top, width: sr.width, height: sr.height},
      boardId: attrOf(stage,'data-board-id'), topicId: attrOf(stage,'data-topic-id'), inert: !!(stage && (stage.inert===true || stage.hasAttribute('inert'))) || !!vp.closest('[inert]'),
      tx: Math.round(tx*1000)/1000, ty: Math.round(ty*1000)/1000, scale: Math.round(scale*100000)/100000, transform: tr.slice(0,240), transformParsed: parsed,
      styleTransform: (surface.style.transform || '').slice(0,240), switchPhase: attrOf(stage,'data-switch-phase')};
  };
  function considerView(tag) {
    const v=O.readView(); if (!v.exists) return;
    if (O.identityView === null && v.transformParsed && Math.abs(v.tx)<0.01 && Math.abs(v.ty)<0.01 && Math.abs(v.scale-1)<0.001) O.identityView={t:v.t,boardId:v.boardId,transform:v.transform};
    const start=O.panOrigin;
    if (O.activeMode==='pan' && !O.firstPan && start && O.dragMove &&
        O.dragMove.t>=O.panArmedAt && v.t>=O.dragMove.t && v.transformParsed &&
        v.boardId===start.boardId && v.topicId===start.topicId && !v.inert &&
        v.tx>start.tx+0.2 && Math.abs(v.ty-start.ty)<=1 && Math.abs(v.scale-start.scale)<0.001) {
      O.firstPan={t:v.t, tx:v.tx, ty:v.ty, scale:v.scale, transform:v.transform,
                  boardId:v.boardId, topicId:v.topicId, firstMoveAt:O.dragMove.t};
    }
    const last=O.lastView; if (!last || JSON.stringify([last.tx,last.ty,last.scale,last.boardId,last.transform]) !== JSON.stringify([v.tx,v.ty,v.scale,v.boardId,v.transform])) {
      if (O.viewChanges.length < 200) O.viewChanges.push({t:v.t, tag:tag, tx:v.tx, ty:v.ty, scale:v.scale, boardId:v.boardId, transform:v.transform.slice(0,120)});
    }
    O.lastView=v;
  }
  O.considerView = considerView;
  O.mutationObserver = new MutationObserver(function (muts) {
    const t=now(); const selected=selectedNow();
    const prev=O.lastSelected || [];
    if (JSON.stringify(prev)!==JSON.stringify(selected)) {
      if (O.selectionChanges.length<100) O.selectionChanges.push({t:t, before:prev.slice(), after:selected.slice(), mutationCount:muts.length, firstCardId:(muts[0] && muts[0].target && attrOf(muts[0].target.closest ? muts[0].target.closest('article[data-im="card"][data-card-id]') : null,'data-card-id')) || null});
      O.lastSelected=selected.slice();
    }
    let relevant=false; for (const m of muts) { if (m.type==='attributes' && (m.attributeName==='style' || m.attributeName==='class')) { const e=m.target; if (e && e.matches && e.matches('.board-surface')) relevant=true; } }
    if (relevant || (O.activeMode==='pan' && !O.firstPan)) considerView('mutation');
  });
  O.mutationObserver.observe(document.documentElement,{subtree:true,childList:true,attributes:true,attributeFilter:['style','class']});
  O.initialSelected = selectedNow(); O.lastSelected=selectedNow();
})()"""

ARM_JS = r"""(opts) => {
  const O=window.__R4_OBS; O.activeMode=opts.mode; O.expectedBoard=opts.boardId; O.captureInput=true; O.inputEvents=[]; O.panArmedAt=performance.now(); O.firstPan=null;
  const armedAt=O.panArmedAt; const seq=O.attempts.length+1;
  O.currentAttempt={seq:seq, mode:opts.mode, armedAt:armedAt};
  return {seq:seq, armedAt:armedAt};
}"""
ARM_NOOP_JS = r"""(opts) => { const O=window.__R4_OBS; O.activeMode=opts.mode; O.expectedBoard=opts.boardId; O.captureInput=true; O.inputEvents=[]; O.panArmedAt=performance.now(); return {seq:O.attempts.length+1, armedAt:O.panArmedAt}; }"""

FIND_BLANK_JS = r"""(opts) => {
  const O=window.__R4_OBS; const v=O.readView();
  if (!v.exists || !v.viewportPositive || v.inert || !v.transformParsed || !(v.scale>0)) return {ok:false, reason:'viewport-or-transform-unavailable'};
  if (v.boardId !== opts.boardId || (opts.topicId && v.topicId !== opts.topicId)) return {ok:false, reason:'scope-not-target', boardId:v.boardId};
  const stage=document.querySelector('[data-im="interactive-stage"]');
  const vp=stage && stage.querySelector('.board-viewport');
  if(!vp) return {ok:false, reason:'no-viewport'};
  const r=vp.getBoundingClientRect();
  const badSel='article[data-im="card"],button,input,textarea,select,a,[role="button"],[role="toolbar"],[role="menu"],[role="dialog"],[contenteditable="true"],[contenteditable=""],canvas[data-im="board-lite-canvas"],[data-im*="toolbar"],[data-im*="tool-bar"]';
  const toolPattern=/toolbar|tool-?bar|board-?tools|floating-?tools|工具栏/i;
  const xs=[0.88,0.93,0.85,0.5,0.55,0.45,0.6,0.4,0.65,0.35,0.52,0.48,0.58,0.42,0.7,0.3,0.75,0.25];
  const ys=[0.5,0.48,0.52,0.46,0.54,0.45,0.55,0.6,0.4,0.62,0.38,0.7,0.3];
  const rejects={};
  for (const fy of ys) for (const fx of xs) {
    const x=Math.round(r.left+r.width*fx), y=Math.round(r.top+r.height*fy);
    if (x<r.left+2 || x>=r.right-2 || y<r.top+2 || y>=r.bottom-2) continue;
    const hit=document.elementFromPoint(x,y);
    if (!hit) continue;
    const blocked=hit.closest(badSel);
    let why=blocked ? 'interactive-or-tool-or-card' : null;
    if (!why && hit.closest('.board-viewport')!==vp) why='outside-viewport';
    if (!why) { let a=hit; let tool=false; while(a && a!==vp.parentElement){ const s=[a.id||'',typeof a.className==='string'?a.className:'',a.getAttribute&&a.getAttribute('data-im')||'',a.getAttribute&&a.getAttribute('aria-label')||''].join(' '); if(toolPattern.test(s)) {tool=true;break;} a=a.parentElement; } if(tool) why='toolbar-ancestor'; }
    if (why) { rejects[why]=(rejects[why]||0)+1; continue; }
    const path=O.pathOf(hit, vp);
    return {ok:true, point:{x,y,fx,fy}, vp:r.toJSON(), hit:O.describe(hit), path:path, checkedAt:performance.now(), view:v,
      checks:{positiveViewport:true, positiveSurface:v.surfacePositive, parsedTransform:v.transformParsed, targetBoard:v.boardId===opts.boardId, insideViewport:!!hit.closest('.board-viewport'), noCardOrToolbarOrControl:!blocked, noToolbarAncestorByName:true}};
  }
  return {ok:false, reason:'no-verified-blank-point', rejects:rejects, view:v};
}"""

FIND_TEXT_CARD_JS = r"""(opts) => {
  const O=window.__R4_OBS; const v=O.readView(); const cardId=opts.cardId;
  if (v.exists && v.boardId!==opts.boardId) return {ok:false,reason:'wrong-board',boardId:v.boardId};
  if (v.exists && v.inert) return {ok:false,reason:'inert-stage'};
  const e=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(cardId)+'"]');
  if(!e) return {ok:false,reason:'text-card-not-mounted'};
  if(!e.closest('[data-im="interactive-stage"]')) return {ok:false,reason:'wrong-stage'};
  if(e.closest('[inert]')) return {ok:false,reason:'inert-card'};
  const r=e.getBoundingClientRect(); if(!(r.width>0 && r.height>0)) return {ok:false,reason:'zero-card-rect'};
  const vp=e.closest('.board-viewport'); if(!vp) return {ok:false,reason:'no-viewport'};
  const vr=vp.getBoundingClientRect();
  const overlap=Math.max(0,Math.min(r.right,vr.right)-Math.max(r.left,vr.left))*Math.max(0,Math.min(r.bottom,vr.bottom)-Math.max(r.top,vr.top));
  if (!(overlap>0)) return {ok:false,reason:'card-outside-viewport'};
  if (e.getAttribute('data-card-state')==='editing') return {ok:false,reason:'editing'};
  const cs=getComputedStyle(e); if(cs.display==='none'||cs.visibility==='hidden'||Number(cs.opacity)===0) return {ok:false,reason:'card-hidden'};
  const rejects={};
  const pts=[[.5,.5],[.45,.45],[.55,.45],[.42,.5],[.55,.55],[.5,.35],[.35,.5],[.5,.65],[.3,.4],[.65,.4],[.4,.4],[.6,.5],[.35,.6],[.65,.55]];
  for(const [fx,fy] of pts){ const x=Math.round(r.left+r.width*fx),y=Math.round(r.top+r.height*fy); if(y<vr.top+2||y>=vr.bottom-2||x<vr.left+2||x>=vr.right-2) continue; const hit=document.elementFromPoint(x,y); if(!hit) continue; const owner=hit.closest('article[data-im="card"]'); if(owner!==e){ rejects['not-owning-card']=(rejects['not-owning-card']||0)+1; continue;} const control=hit.closest('button,a,input,textarea,select,[role="button"],[contenteditable="true"],[contenteditable=""],svg,canvas'); if(control){ rejects['owned-control-or-rich-content']=(rejects['owned-control-or-rich-content']||0)+1; continue;} return {ok:true, point:{x,y,fx,fy}, checkedAt:performance.now(), card:{cardId:cardId, rect:{left:r.left,top:r.top,width:r.width,height:r.height}, overlap:Math.round(overlap), state:e.getAttribute('data-card-state'), inert:false, visible:true}, hit:O.describe(hit), path:O.pathOf(hit,e), checks:{expectedTextCard:true,ownedHit:true,positiveRenderedRect:true,overlapsViewport:true,notEditing:true,noControlOrEditableTarget:true}};
  }
  return {ok:false,reason:'no-verified-inside-hit',rejects:rejects,cardRect:{left:r.left,top:r.top,width:r.width,height:r.height}};
}"""

AFTER_ATTEMPT_JS = r"""(opts) => {
  const O=window.__R4_OBS; O.captureInput=false; O.activeMode='none';
  const v=O.readView();
  return {checkAt:performance.now(), view:v, inputEvents:O.inputEvents.slice(), firstPan:O.firstPan ? Object.assign({},O.firstPan) : null,
    selected: [...document.querySelectorAll('article[data-im="card"].selected')].map(e=>e.getAttribute('data-card-id')),
    selectionChanges:O.selectionChanges.slice(), attempts:O.attempts.slice(-3),
    editing: [...document.querySelectorAll('[contenteditable="true"],textarea,input')].filter(e=>{const cr=e.getBoundingClientRect(); return cr.width>0 && cr.height>0 && e===document.activeElement;}).map(e=>O.describe(e)),
    activeElement:O.describe(document.activeElement)};
}"""


def ptime(page):
    return float(page.evaluate("() => performance.now()"))


def summary_from_snapshot(snap, diag):
    marks = [m for m in snap.get("marks", []) if m.get("source") == "auto"]
    first = {}
    for m in marks:
        if m["name"] not in first: first[m["name"]] = m
    req_id = first["T2"]["detail"]["requestId"] if "T2" in first else None
    req = next((r for r in snap["requests"] if r["id"] == req_id), None)
    t0 = first["T0"]["t"]
    return {"marks": {k: {"t": m["t"], "detail": m.get("detail")} for k, m in first.items()},
            "relativeMs": {k: round(m["t"] - t0, 3) for k, m in first.items() if m.get("t") is not None},
            "request": req, "t2T3Checks": {"sameRequestId": bool(req and first["T2"]["detail"]["requestId"] == first["T3"]["detail"]["requestId"]),
                "sameTargetBoard": bool(req and first["T2"]["detail"]["boardId"] == first["T3"]["detail"]["boardId"] == snap["config"]["boardId"]),
                "t2EqualsRequestT0": bool(req and first["T2"]["t"] == req["t0"]), "t3EqualsRequestTDone": bool(req and first["T3"]["t"] == req["tDone"]),
                "requestDurationMs": round(req["tDone"] - req["t0"], 3) if req else None,
                "correctedT3Ms": round(req["tDone"] - t0, 3) if req else None,
                "postResponseWaitToT4Ms": round(first["T4"]["t"] - req["tDone"], 3) if req and "T4" in first else None},
            "t7T8Checks": {"formalPassiveMode": snap.get("measurementMode") == "formal-passive-load-and-visibility", "diagnosticDecodeEnabled": snap.get("diagnosticDecode", {}).get("enabled", None),
                "diagnosticProbeDecodeCalls": snap.get("diagnosticDecode", {}).get("calls", None), "t7ActiveDecode": first.get("T7", {}).get("detail", {}).get("activeDecode"),
                "t8ActiveDecode": first.get("T8", {}).get("detail", {}).get("activeDecode"), "targetCountFromT8": first.get("T8", {}).get("detail", {}).get("targetImageCount"),
                "readyCountFromT8": first.get("T8", {}).get("detail", {}).get("readyCount"), "stableFramesFromT8": first.get("T8", {}).get("detail", {}).get("stableFrames")},
            "diagnosticProbeAfterFormal": diag.get("summary") if diag else None}


def run_diagnostic_probe(page, env, out, formal_snap, formal_export):
    """Actual browser active-decode check on the SAME opened page AFTER formal raw is frozen."""
    targets = list(env.layout["expectedVisibleImageAttachments"])
    page.evaluate("() => window.__A3_OPENING.reset({config:true})")
    page.evaluate("""(patch) => window.__A3_OPENING.configure(patch)""", {"boardId": env.board, "topicId": env.topic,
        "autoTargets": False, "autoResetOnEntry": False, "diagnosticDecode": True, "targetAttachmentIds": targets,
        "stableFrames": 3, "idleMs": 300, "heartbeatMs": 250, "maxDurationMs": 5000})
    started = page.evaluate("() => { const O=window.__A3_OPENING; O.start(); return O.now(); }")
    # A short sample window only on already-open page; no new open, no extra input.
    t_deadline = time.monotonic() + 8.0
    diag_snap = None
    while time.monotonic() < t_deadline:
        page.wait_for_timeout(100)
        st = page.evaluate("() => { const O=window.__A3_OPENING; const s=O.snapshot(); return {phase:O.phase, autoMarks:s.autoMarks, calls:s.diagnosticDecode.calls}; }")
        if "T8" in st["autoMarks"] and "T9" in st["autoMarks"]:
            page.wait_for_timeout(120)  # repeated frames after stable: diagnostic calls must still stay one per element/source
            page.evaluate("() => window.__A3_OPENING.stop()")
            diag_snap = json.loads(page.evaluate("() => window.__A3_OPENING.export()"))
            break
    if diag_snap is None:
        page.evaluate("() => window.__A3_OPENING.stop()")
        diag_snap = json.loads(page.evaluate("() => window.__A3_OPENING.export()"))
    diag_checks = {"schema": "qio-phase4a3-closeout-r2-diagnostic/v1", "round": out.name, "formalMetricsUnaffectedBecauseRawFrozenFirst": True,
        "formalSnapshotSha256": __import__("hashlib").sha256(formal_export.encode("utf-8")).hexdigest(), "separateResetStartOnSamePage": True,
        "measurementMode": diag_snap.get("measurementMode"), "config": diag_snap.get("config"), "calls": diag_snap.get("diagnosticDecode", {}).get("calls"),
        "entries": diag_snap.get("diagnosticDecode", {}).get("entries"), "entriesCount": len(diag_snap.get("diagnosticDecode", {}).get("entries", [])),
        "uniqueElementsWithInFlightChecked": None, "state": {"diagnosticDecodePending": diag_snap.get("state", {}).get("diagnosticDecodePending"), "diagnosticDecodeCalls": diag_snap.get("state", {}).get("diagnosticDecodeCalls")},
        "autoMarks": diag_snap.get("autoMarks"), "notes": "UA may coalesce simultaneous native decode calls; probe logic starts one Promise per unique element+current source. Active diagnostic after T9, not formal timing."}
    diag_checks["checks"] = {"diagnosticMode": diag_checks["measurementMode"] == "diagnostic-active-decode", "callsEqualEntryCount": diag_checks["calls"] == diag_checks["entriesCount"],
        "allEntriesHavePromise": all(e.get("hasPromise") for e in diag_checks["entries"]), "noSuperseded": all(not e.get("superseded") for e in diag_checks["entries"]),
        "callsLooksLikeVisibleImagesNotPerFrameMultiplier": diag_checks["calls"] is not None and diag_checks["calls"] <= 8 and diag_checks["calls"] >= 1,
        "formalRawUnequalToDiagnostic": formal_snap.get("measurementMode") == "formal-passive-load-and-visibility"}
    return diag_snap, diag_checks


def run_s1_round(plan_i, args, result_dir, guard):
    mode = PLANS[plan_i]
    round_doc = {"schema": "qio-phase4a3-closeout-r4/v1", "scenario": "S1", "round": plan_i, "purpose": mode, "version": "A1",
        "baseline": C.A1_SHA, "startedAt": h.now_iso(), "valid": False, "sampleClassification": None, "invalidReasons": [], "errors": [], "started": False}
    t_round0 = time.time(); env = None; mon = None; br = ctx = raw_page = page = None; env_prepared = False
    # Same runner admission: no backend/browser/fixtures launch if resources are not healthy or a lease is active.
    pre, admitted = R.admit_for_launch(guard)
    if not admitted:
        doc = R.write_blocked_round(result_dir, "S1", plan_i, pre)
        doc.update({"schema": "qio-phase4a3-closeout-r4/v1", "purpose": mode, "baseline": C.A1_SHA, "attemptGuard": pre.get("attempt")})
        blocked_root = Path(result_dir) / "invalid-resource-limit" / "S1" / ("r%d-%s" % (plan_i, pre.get("outcome", "BLOCKED")))
        h.write_json(blocked_root / "round.json", doc)
        try: guard.finish()
        except Exception: pass
        return doc
    out = Path(result_dir) / "S1" / ("r%d" % plan_i); out.mkdir(parents=True, exist_ok=True)
    env = C.ScenarioEnv("S1", args.dist, args.src, Path(args.run_dir), Path(result_dir), sys.executable)
    h.write_json(out / "round.json", round_doc); h.write_json(out / "resource-guard.json", guard.report())
    formal_raw_bytes = None
    try:
        env.prepare(reset=True); env_prepared = True
        round_doc["seed"] = env.seed_doc; round_doc["fixture"] = {"runRoot": str(Path(args.run_dir)), "reusedOriginalScenarioGenerator": True,
            "seed": 4310, "count": 20, "width": 3200, "height": 2400, "quality": 86, "layout": "S1 10 image + 10 text + 5 docs; first screen 8 target images",
            "originalS1UploadManifestHashesMatched": 20}
        guard.register_process(env.be.proc.pid, "isolated-backend"); guard.register_owned_descendants("round-playwright-driver")
        guard.check_during_round()
        with sync_playwright() as pw:
            br, ctx, raw_page, errs = C.new_page(pw, env, out)
            guard.register_owned_descendants("round-browser-or-driver")
            mon = rm.MonitorThread(root_pids=[env.be.proc.pid], pids=R.registered_pids(guard), exclude_pids=[os.getpid()], measurement_pid=os.getpid(), embedded=True, interval_s=guard.interval_s, thresholds=guard.monitor_thresholds(), out_path=str(out / "monitor.jsonl"), summary_path=str(out / "monitor-summary.json"), abort_file=str(out / "monitor-abort.json"))
            guard.attach_monitor(mon); guard._monitor = mon; guard.observe_launched(mon)
            # Actual round-owned closes are registered after monitor observe so guard.shutdown reverses to page/context/browser/env/monitor.
            guard.register_cleanup(*R.guard_closer("owned-isolated-backend-static-fake", env.stop))
            guard.register_cleanup(*R.guard_closer("owned-isolated-browser", br.close))
            guard.register_cleanup(*R.guard_closer("owned-context", ctx.close))
            guard.register_cleanup(*R.guard_closer("owned-page", raw_page.close))
            page = rg.GuardedPage(raw_page, guard)
            mon.start(); guard.check_during_round()
            round_doc["monitorPidsAtStart"] = {"backend": env.be.proc.pid, "registeredPids": R.registered_pids(guard), "ownedOnly": True}
            round_doc["browserVersion"] = br.version; round_doc["viewport"] = {"width": C.VIEWPORT[0], "height": C.VIEWPORT[1], "dpr": C.DPR, "boardViewportCssPx": [1600,900]}
            round_doc["started"] = True
            round_doc["artifacts"] = {"frozenDist": str(env.dist), "backendSrc": str(env.src), "realBackendHealth": True, "originalFixtureHashesSource": str(HERE.parent / "data" / "S1" / "uploads-progress.json")}
            # Conversation is fully established before measuring; only the interactive-mode entry click starts the clock.
            page.add_init_script(R4_OBSERVER_JS)
            # Navigate once, then install the read-only observer before the T0 click.
            nav = C.goto_conversation(page, env); round_doc["navigation"] = nav; page.wait_for_timeout(350)
            page.evaluate("() => { " + R4_OBSERVER_JS + " }")
            C.reset_and_configure_opening(page, env, env.layout["expectedVisibleImageAttachments"])
            cfg0 = page.evaluate("() => window.__A3_OPENING.config")
            round_doc["probeConfigBeforeT0"] = cfg0
            assert cfg0.get("diagnosticDecode") is False, "formal R4 must run passive probe"
            # Actual entry click = T0 (opening probe capture-phase, trusted Playwright mouse.click).
            pt, click_wall_python = C.click_mode(page, C.CLICK_SEL); guard.check_during_round()
            round_doc["entryClickPoint"] = pt; round_doc["entryClickPythonWallNotUsedForMetrics"] = click_wall_python
            t_attempt0 = page.evaluate("() => { const O=window.__A3_OPENING; const m=O.marks.find(x=>x.name==='T0'); return m?m.t:null; }")
            # Wait until first registered T0 is present in page clock (capture-phase click has arrived).
            t0_wait0 = time.monotonic()
            while t_attempt0 is None and time.monotonic() - t0_wait0 < 5.0:
                page.wait_for_timeout(50); t_attempt0 = page.evaluate("() => { const O=window.__A3_OPENING; const m=O.marks.find(x=>x.name==='T0'); return m?m.t:null; }")
            assert t_attempt0 is not None, "T0 actual entry click not captured"
            round_doc["t0"] = t_attempt0
            attempts = []
            observed = {"firstPan": None, "panSuccessAt": None, "selectedSuccessAt": None}
            t_loop = time.monotonic()
            while time.monotonic() - t_loop < 36.0:
                guard.check_during_round()
                # api.autoMarks is not a property on the API object; use the auto
                # entries in the read-only public marks array for loop supervision.
                st = page.evaluate("() => { const O=window.__A3_OPENING; return {phase:O.phase, marks:O.marks.filter(m => m.source === 'auto').map(m => m.name), now:O.now()}; }")
                if mode == "earliest-pan" and observed["firstPan"] is None:
                    # At each poll: wait for actual valid geometry, then immediately issue one real short drag on verified blank space.
                    # Poll pacing is not counted as theoretical earliest software operability; this records a real-input witness.
                    armed = None
                    try:
                        armed = page.evaluate("(opts) => { const O=window.__R4_OBS; const r=(" + FIND_BLANK_JS + ")(opts); if(!r.ok) return r; O.panOrigin=r.view; O.dragDown=O.dragMove=null; O.activeMode=opts.mode; O.expectedBoard=opts.boardId; O.captureInput=true; O.inputEvents=[]; O.panArmedAt=performance.now(); O.firstPan=null; O.currentAttempt={seq:O.attempts.length+1, mode:opts.mode, armedAt:O.panArmedAt, find:r}; return Object.assign({armedAt:O.panArmedAt, seq:O.currentAttempt.seq},r); }", {"mode": "pan", "boardId": env.board})
                    except rg.ResourceLimitAbort: raise
                    except Exception as ex:
                        armed = {"ok": False, "reason": "evaluate-exception", "error": str(ex)[:150]}
                    if armed and armed.get("ok"):
                        p = armed["point"]; x, y = p["x"], p["y"]
                        # Real Playwright browser input methods only; no synthetic MouseEvent or app state writes.
                        page.mouse.move(x, y)
                        page.mouse.down()
                        try:
                            for k in range(1, 5):
                                page.mouse.move(x + DRAG_DX * k / 4.0, y)
                                page.wait_for_timeout(1)
                        finally:
                            page.mouse.up()
                        page.wait_for_timeout(16)
                        obs = page.evaluate(AFTER_ATTEMPT_JS, {})
                        rec = {"kind": "pan", "find": armed, "index": len(attempts)+1, "from": [x,y], "to": [x+DRAG_DX,y], "after": obs,
                               "confirmedAt": obs["firstPan"]["t"] if obs.get("firstPan") else None}
                        attempts.append(rec)
                        if obs.get("firstPan") is not None:
                            observed["firstPan"] = obs["firstPan"]; observed["panSuccessAt"] = obs["firstPan"]["t"]; observed["panSuccessAttemptIndex"] = len(attempts)
                            observed["panAfter"] = obs; break
                        if len(attempts) >= 80:
                            break
                    else:
                        if not attempts and (len([a for a in attempts]) == 0):
                            pass
                        # transient readiness not met: loop again; this is a wait, not an input attempt
                elif mode == "earliest-select" and observed["selectedSuccessAt"] is None:
                    armed = None
                    try:
                        armed = page.evaluate("(opts) => { const O=window.__R4_OBS; const r=(" + FIND_TEXT_CARD_JS + ")(opts); if(!r.ok) return r; O.activeMode='select'; O.expectedBoard=opts.boardId; O.captureInput=true; O.inputEvents=[]; O.panArmedAt=performance.now(); O.currentAttempt={seq:O.attempts.length+1, mode:'select', armedAt:O.panArmedAt, find:r}; return Object.assign({armedAt:O.panArmedAt, seq:O.currentAttempt.seq},r); }", {"mode": "select", "boardId": env.board, "cardId": TEXT_CARD})
                    except rg.ResourceLimitAbort: raise
                    except Exception as ex:
                        armed = {"ok": False, "reason": "evaluate-exception", "error": str(ex)[:150]}
                    if armed and armed.get("ok"):
                        p = armed["point"]; x, y = p["x"], p["y"]
                        # Real Playwright browser click: move, down, up. Single click; no dblclick/keyboard.
                        page.mouse.click(x, y)
                        page.wait_for_timeout(16)
                        obs = page.evaluate(AFTER_ATTEMPT_JS, {})
                        hits = [ev for ev in obs.get("selectionChanges", []) if ev.get("t", 0) >= armed["armedAt"] and TEXT_CARD in ev.get("after", [])]
                        rec = {"kind": "select", "find": armed, "index": len(attempts)+1, "point": [x,y], "cardId": TEXT_CARD, "after": obs, "confirmedAt": hits[0]["t"] if hits else None}
                        attempts.append(rec)
                        if hits:
                            observed["selectedSuccessAt"] = hits[0]["t"]; observed["selectionChange"] = hits[0]; observed["selectSuccessAttemptIndex"] = len(attempts); observed["selectAfter"] = obs
                            break
                        if len(attempts) >= 100:
                            break
                # Break when loop settled and either no T6 mode, or success observed; for T6 modes allow early success to complete at T9 later.
                if st["phase"] in ("settled", "timeout", "stopped"):
                    if mode == "normal-passive": break
                    if observed["firstPan"] is not None or observed["selectedSuccessAt"] is not None: break
                    if st["phase"] == "timeout": break
                # Leave scheduling room for the existing MonitorThread and the browser event loop; a
                # sub-5 ms Python Playwright polling cadence can starve resource sampling. 12 ms is
                # only driver readiness polling and is never claimed as the theoretical earliest time.
                page.wait_for_timeout(12 if mode == "earliest-select" else 4)
            if observed["firstPan"] is None and mode == "earliest-pan" and len(attempts) == 0:
                # do not hang: all observation evidence later shows why no real input witness exists
                pass
            # Wait for the corrected passive probe to record T9/settled or its configured bound.
            phase = C.wait_open_phase(page, 33.0)
            guard.check_during_round()
            page.wait_for_timeout(100)  # observer callbacks, not a boundary timestamp or counted wait
            export = page.evaluate("() => window.__A3_OPENING.export()")
            formal_raw_bytes = export.encode("utf-8")
            snap = json.loads(export)
            h.write_json(out / "opening.json", snap)
            round_doc["phase"] = phase
            t7 = next((m["t"] for m in snap["marks"] if m["source"] == "auto" and m["name"] == "T7"), None)
            t8 = next((m["t"] for m in snap["marks"] if m["source"] == "auto" and m["name"] == "T8"), None)
            round_doc["openingSummary"] = summary_from_snapshot(snap, None)
            round_doc["rawSnapshotPath"] = str(out / "opening.json")
            round_doc["rawSnapshotSha256"] = __import__("hashlib").sha256(formal_raw_bytes).hexdigest()
            # Freeze formal raw BEFORE any active-decode diagnostic; diagnostic never enters formal timing fields.
            if mode == "earliest-pan":
                obs = page.evaluate(AFTER_ATTEMPT_JS, {})
                finalv = obs["view"]; fp = observed["firstPan"]
                t8 = snap["marks"] and next((m["t"] for m in snap["marks"] if m["source"] == "auto" and m["name"] == "T8"), None)
                t7 = snap["marks"] and next((m["t"] for m in snap["marks"] if m["source"] == "auto" and m["name"] == "T7"), None)
                # Post-init persistence check is after T9 and not a new T6 calculation.
                guard.check_during_round(); page.wait_for_timeout(400)
                persist = page.evaluate("() => window.__R4_OBS.readView()")
                inp = next((e for e in (attempts[0]["after"].get("inputEvents", []) if attempts else []) if e.get("type") == "pointerdown"), None)
                successful_attempt = attempts[observed.get("panSuccessAttemptIndex", 0)-1] if observed.get("panSuccessAttemptIndex") else None
                end_view = successful_attempt["after"]["view"] if successful_attempt else {}
                retained = bool(fp and end_view and persist.get("boardId")==env.board and
                                abs(end_view["tx"]-successful_attempt["find"]["view"]["tx"]-DRAG_DX)<=1 and
                                abs(persist["tx"]-end_view["tx"])<=1 and abs(persist["ty"]-end_view["ty"])<=1 and
                                abs(persist["scale"]-end_view["scale"])<.001)
                if fp is not None and inp is not None:
                    round_doc["T6Input"] = inp["t"]
                    round_doc["T6Pan"] = fp["t"]
                    round_doc["T6InputKind"] = "page pointerdown capture of first actual operation input"
                    round_doc["T6PanConfirmedBy"] = "actual board-surface computed transform change observed via MutationObserver"
                    round_doc["metricsMs"] = {"T6PanMinusT0": round(fp["t"] - t_attempt0, 3), "T6PanMinusT6Input": round(fp["t"] - inp["t"], 3),
                        "T8MinusT6Pan": round(t8 - fp["t"], 3) if t8 is not None else None, "T7MinusT6Pan": round(t7 - fp["t"], 3) if t7 is not None else None}
                round_doc["panObservation"] = {"attemptsCount": len(attempts), "attempts": attempts, "firstPan": fp, "firstConfirmedInputAt": inp["t"] if inp else None,
                    "selectedSuccessAt": None, "afterSettle": obs, "afterT9Extra400ms": persist,
                    "notOverwrittenAfterInit": retained,
                    "initialView": snap.get("state", {}).get("lastObserved"), "dragPx": [DRAG_DX, 0],
                    "firstAttemptWasSuccessful": bool(observed.get("panSuccessAttemptIndex") == 1),
                    "limitation": "First real input witness gives a latest confirmed time, not the theoretical minimum software-reactable instant; failed earlier attempts are recorded if present."}
                # Restore initial view using only real opposite pointer drags on blank viewport points after the evidence check.
                restores = []
                if fp is not None:
                    for rindex in range(1, 4):
                        guard.check_during_round()
                        blank = C.A._raw_find_blank if hasattr(C.A, "_raw_find_blank") else None
                        # Use the existing action helper's blank-point finder (read-only DOM hit test)
                        from phase4a3_actions import find_blank_point
                        bp = find_blank_point(page, 0.5, 0.93)
                        if not bp: break
                        sv = page.evaluate("() => window.__R4_OBS.readView()")
                        dx = -float(sv.get("tx",0)); dy = -float(sv.get("ty",0))
                        if abs(dx) <= 0.5 and abs(dy) <= 0.5: break
                        x, y = bp["x"], bp["y"]
                        page.mouse.move(x, y); page.mouse.down()
                        try:
                            for k in range(1,5):
                                page.mouse.move(x + dx*k/4.0, y + dy*k/4.0)
                            page.wait_for_timeout(20)
                        finally: page.mouse.up()
                        page.wait_for_timeout(100)
                        restores.append({"from": [x,y], "dx": round(dx,2), "dy": round(dy,2), "after": page.evaluate("() => window.__R4_OBS.readView()")})
                round_doc["restorationByRealPointer"] = restores
                round_doc["restoredView"] = page.evaluate("() => window.__R4_OBS.readView()")
                round_doc["valid"] = bool(fp is not None and inp is not None and round_doc["panObservation"]["notOverwrittenAfterInit"] and t8 is not None and t7 is not None)
            elif mode == "earliest-select":
                obs = page.evaluate(AFTER_ATTEMPT_JS, {})
                t8 = snap["marks"] and next((m["t"] for m in snap["marks"] if m["source"] == "auto" and m["name"] == "T8"), None)
                t7 = snap["marks"] and next((m["t"] for m in snap["marks"] if m["source"] == "auto" and m["name"] == "T7"), None)
                tsel = observed["selectedSuccessAt"]
                guard.check_during_round(); page.wait_for_timeout(500)
                persist = page.evaluate("() => { const O=window.__R4_OBS; return {view:O.readView(), selected:[...document.querySelectorAll('article[data-im=\"card\"].selected')].map(e=>e.getAttribute('data-card-id')), focusing:O.describe(document.activeElement), editing:[...document.querySelectorAll('article[data-im=\"card\"][data-card-state=\"editing\"]')].length}; }")
                inp = next((e for e in (attempts[0]["after"].get("inputEvents", []) if attempts else []) if e.get("type") == "pointerdown"), None)
                if tsel is not None and inp is not None:
                    round_doc["T6Input"] = inp["t"]
                    round_doc["T6Select"] = tsel
                    round_doc["T6InputKind"] = "page pointerdown capture of first actual operation input"
                    round_doc["T6SelectConfirmedBy"] = "actual selected card class observation via MutationObserver, final DOM re-read after init/settle"
                    round_doc["metricsMs"] = {"T6SelectMinusT0": round(tsel - t_attempt0, 3), "T6SelectMinusT6Input": round(tsel - inp["t"], 3),
                        "T8MinusT6Select": round(t8 - tsel, 3) if t8 is not None else None, "T7MinusT6Select": round(t7 - tsel, 3) if t7 is not None else None}
                round_doc["selectionObservation"] = {"attemptsCount": len(attempts), "attempts": attempts, "selectedSuccessAt": tsel, "selectionChange": observed.get("selectionChange"),
                    "firstConfirmedInputAt": inp["t"] if inp else None, "afterSettle": obs, "afterT9Extra500ms": persist, "targetTextCardId": TEXT_CARD,
                    "notOverwrittenAfterInit": bool(tsel is not None and TEXT_CARD in persist.get("selected", [])),
                    "initialSelected": snap.get("state", {}).get("selected", []), "targetCardWasInT5": bool("T5" in round_doc["openingSummary"]["marks"] and TEXT_CARD in round_doc["openingSummary"]["marks"]["T5"]["detail"].get("visibleCardIds", [])),
                    "firstAttemptWasSuccessful": bool(observed.get("selectSuccessAttemptIndex") == 1), "editingCardsAfter": persist.get("editing"),
                    "limitation": "Click witness proves the card accepted a real single click and selection remained after initialization; not a theoretical minimum software-reactable instant. No body/keyboard editing or board submission was issued."}
                round_doc["valid"] = bool(tsel is not None and inp is not None and round_doc["selectionObservation"]["notOverwrittenAfterInit"] and t8 is not None and t7 is not None and persist.get("editing")==0)
            else:
                obs = page.evaluate("() => { const O=window.__R4_OBS; return {capturedInputs:O.captureInput, inputEvents:O.inputEvents, attempts:O.attempts, selectedChanges:O.selectionChanges, finalSelected:[...document.querySelectorAll('article[data-im=\"card\"].selected')].map(e=>e.getAttribute('data-card-id'))}; }")
                round_doc["normalPassiveObservation"] = {"noOperationInputSentDuringOpening": True, "observerCapturedInputEvents": obs, "T6Pan": None, "T6Select": None,
                    "limitation": "Formal passive round intentionally issues no interaction after T0; T6 requires separate pan/select rounds."}
                round_doc["valid"] = bool(round_doc["openingSummary"]["t7T8Checks"]["formalPassiveMode"] and round_doc["openingSummary"]["t7T8Checks"]["diagnosticProbeDecodeCalls"] == 0 and t8 is not None and t7 is not None)
            # Actual browser R2 diagnostic on the SAME opened page, explicitly separate from already-frozen formal raw.
            ds, dc = run_diagnostic_probe(page, env, out, snap, export)
            h.write_json(out / "diagnostic-decode.json", ds)
            h.write_json(out / "diagnostic-decode-checks.json", dc)
            round_doc["diagnosticDecodeAfterFormal"] = dc
            round_doc["openingSummary"]["diagnosticProbeAfterFormal"] = {"mode": dc.get("measurementMode"), "calls": dc.get("calls"), "entries": dc.get("entriesCount"), "checks": dc.get("checks"), "path": str(out / "diagnostic-decode.json"), "notFormalTiming": True}
            h.write_json(out / "round.json", round_doc)
            round_doc["pageErrors"] = errs[:20]
            guard.check_during_round()
    except BaseException as ex:
        guard.end_attempt(error=str(ex)[:300]); round_doc["errors"].append(str(ex)[:600]); round_doc["traceback"] = traceback.format_exc()[-3500:]
        if isinstance(ex, rg.ResourceLimitAbort): round_doc["resourceAbort"] = str(ex); round_doc["sampleClassification"] = rg.INVALID; round_doc["valid"] = False
        print("[R4 ERROR]", mode, traceback.format_exc()[-2000:], flush=True)
    finally:
        try:
            if mon is not None:
                mon.request_stop("r4_round_complete"); mon.join(timeout=8); ms = mon.summary
                if ms:
                    round_doc["monitorSummary"] = {k: ms.get(k) for k in ("sample_count", "duration_s", "interval_s", "status", "exceedances", "hard_exceedance_count", "heuristic_exceedance_count")}
                    round_doc["monitorSummaryFull"] = ms
        except Exception: print("monitor stop err", traceback.format_exc()[-300:], flush=True)
        try: round_doc["ownedShutdown"] = guard.shutdown_owned_processes()
        except Exception: print("guard shutdown err", traceback.format_exc()[-300:], flush=True)
        try:
            if env is not None: env.stop()
        except Exception: pass
        guard.end_attempt()
        report = guard.report(); round_doc["resourceGuard"] = report
        h.write_json(out / "resource-guard.json", report)
        outcome = report.get("outcome")
        if report.get("invalidSample") or outcome == rg.INVALID:
            round_doc["valid"] = False; round_doc["sampleClassification"] = rg.INVALID
            reason = rg.INVALID + ":" + ",".join(str(r.get("code")) for r in report.get("abortReasons", []))
            if reason not in round_doc["invalidReasons"]: round_doc["invalidReasons"].append(reason)
            archive = rg.archive_invalid_attempt(out, "S1-r%d" % plan_i)
            if archive: round_doc["invalidArchive"] = archive
        elif outcome == rg.VALID and not round_doc["errors"]:
            round_doc["sampleClassification"] = rg.VALID
        elif outcome == "INVALID_OTHER_ERROR":
            round_doc["sampleClassification"] = "INVALID_OTHER_ERROR"
        guard.finish()
    round_doc["endedAt"] = h.now_iso(); round_doc["elapsedWallMs"] = round((time.time() - t_round0) * 1000, 1)
    final_path = Path(round_doc.get("invalidArchive", out))
    h.write_json(final_path / "round.json", round_doc)
    h.write_json(final_path / "resource-guard.json", guard.report())
    print("[R4 done]", mode, "valid", round_doc.get("valid"), "classification", round_doc.get("sampleClassification"), "phase", round_doc.get("phase"), "metrics", round_doc.get("metricsMs"), "attempts", len(round_doc.get("panObservation",{}).get("attempts",[]) or round_doc.get("selectionObservation",{}).get("attempts",[])), flush=True)
    return round_doc


def collect_summary(result_dir):
    """Derive the compact summary strictly from newly produced raw JSON files (no filling)."""
    out = {"schema": "qio-phase4a3-closeout-r4-summary/v1", "measuredAt": h.now_iso(), "baseline": C.A1_SHA,
        "dist": str(C.DIST_DEFAULT), "backend": str(C.SRC_DEFAULT), "layout": "S1", "probeVersion": "4a3-opening-2", "rounds": [], "notes": [
            "This is a new limited S1 closeout measurement, separate from and never pooled with formal Phase4A3 S0-S4 stats.",
            "Only 3 successful scheduled opening rounds: passive, earliest real pan, earliest real select. Brief active decode occurs after freezing formal raw, never in T0..T9 metrics.",
            "All cross-boundary statistics use the same browser clock; no uncalibrated Python-wall-minus-browser clock is used.",
            "T6 is a real-input witness: if the first actual input succeeded it proves operable by that time, not a theoretical minimum software-reactable instant. If earlier real attempts failed, try input arrives and mutation observed times bound the interval; raw attempts records retain each failed input.",
            "T7/T8 are passively loaded + visible conditions, not exact final decode/raster/composite/paint; T8 may be after T6 or before it depending round."], "data": {}}
    rawdir = Path(result_dir) / "S1"
    for i, mode in PLANS.items():
        d = rawdir / ("r%d" % i); rp = d / "round.json"; rawp = d / "opening.json"
        if not rp.exists() or not rawp.exists():
            out["rounds"].append({"round": i, "purpose": mode, "status": "UNMEASURED_OR_INVALID", "roundFilePresent": rp.exists(), "rawFilePresent": rawp.exists()}); continue
        rd = json.loads(rp.read_text(encoding="utf-8")); snap = json.loads(rawp.read_text(encoding="utf-8"))
        sumry = summary_from_snapshot(snap, rd.get("diagnosticDecodeAfterFormal"))
        row = {"round": i, "purpose": mode, "valid": rd.get("valid"), "sampleClassification": rd.get("sampleClassification"), "phase": rd.get("phase"),
               "marksMs": sumry["relativeMs"], "request": sumry["request"], "t2T3Checks": sumry["t2T3Checks"], "t7T8Checks": sumry["t7T8Checks"],
               "requestDurationMs": sumry["t2T3Checks"]["requestDurationMs"], "correctedT3Ms": sumry["t2T3Checks"]["correctedT3Ms"], "postResponseWaitToT4Ms": sumry["t2T3Checks"]["postResponseWaitToT4Ms"],
               "T0": rd.get("t0"), "T6Input": rd.get("T6Input"), "T6Pan": rd.get("T6Pan"), "T6Select": rd.get("T6Select"), "metricsMs": rd.get("metricsMs"),
               "panObservation": {k: rd.get("panObservation", {}).get(k) for k in ("attemptsCount","firstAttemptWasSuccessful","firstPan","notOverwrittenAfterInit","dragPx")} if mode == "earliest-pan" else None,
               "selectionObservation": {k: rd.get("selectionObservation", {}).get(k) for k in ("attemptsCount","firstAttemptWasSuccessful","selectedSuccessAt","notOverwrittenAfterInit","targetTextCardId","targetCardWasInT5","editingCardsAfter")} if mode == "earliest-select" else None,
               "diagnosticDecodeAfterFormal": rd.get("diagnosticDecodeAfterFormal"), "restoredView": rd.get("restoredView"),
               "monitorSummary": rd.get("monitorSummary"), "resourceGuard": {k: rd.get("resourceGuard", {}).get(k) for k in ("outcome","attempt","samplesSeen","maxima","abortReasons","sampleValid","invalidSample")},
               "rawSnapshotSha256": rd.get("rawSnapshotSha256"), "artifacts": {"round": str(rp), "opening": str(rawp), "diagnostic": str(d/"diagnostic-decode.json")}}
        out["rounds"].append(row); out["data"]["r%d" % i] = {k: row[k] for k in ("purpose","T0","T6Input","T6Pan","T6Select","metricsMs","requestDurationMs","correctedT3Ms","postResponseWaitToT4Ms") if k in row}
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dist", default=C.DIST_DEFAULT); ap.add_argument("--src", default=C.SRC_DEFAULT)
    ap.add_argument("--run-dir", default=str(RUN_DEFAULT)); ap.add_argument("--result-dir", default=str(RESULT_DEFAULT)); ap.add_argument("--plan", type=int, choices=[1,2,3]); ap.add_argument("--summary-only", action="store_true")
    a = ap.parse_args(); rd = Path(a.result_dir)
    if a.summary_only:
        s = collect_summary(rd); h.write_json(rd / "r4-summary.json", s); print(json.dumps(s["data"], ensure_ascii=False, indent=2)); return 0
    # Hard rail: a clean output path only; never overwrite existing opening raw or old formal data.
    if (rd / "S1" / "r1").exists() and not a.plan:
        raise SystemExit("r4 closeout results already exist; refuse overwrite (summary-only to read)")
    guards = {i: rg.ResourceGuard(lease_path=str(Path.home() / "AppData/Local/Temp/qio-a3-closeout-r4.lease")) for i in range(1,4)}
    plans = [a.plan] if a.plan else [1,2,3]
    max_new_process_rss_observation = None
    all_docs = {}
    for i in plans:
        guard = guards[i]
        def once(g, i=i):
            # main() only links the same guard through the runner's admission/recovery wrapper.
            return run_s1_round(i, a, rd, g)
        doc = R.run_with_limited_recovery(guard, once, rd, "S1-r%d" % i)
        all_docs[i] = doc
        if not doc.get("valid") and doc.get("sampleClassification") != rg.BLOCKED:
            print("[R4 nonvalid round]", i, doc.get("errors"), flush=True)
        # Do not launch the next round while this round's guard has not fully finished/closed its resources.
        if guard.report().get("leaseHeld"):
            raise RuntimeError("round-owned guard lease did not release")
    s = collect_summary(rd); s["measurementCounts"] = {"newS1SuccessfulOpenRounds": sum(1 for d in all_docs.values() if d.get("valid")), "planned": len(plans), "extraToolRetries": sum(max(0,int((d.get("resourceGuard") or {}).get("attempt") or 1)-1) for d in all_docs.values())}
    h.write_json(rd / "r4-summary.json", s); print(json.dumps(s["data"], ensure_ascii=False, indent=2), flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
