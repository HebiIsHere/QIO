# -*- coding: utf-8 -*-
"""Agent D R6 Playwright measurement wrappers: real mouse input, rAF input/render split,
first-mount split and business-result verification.

No production QIO imports. Expected geometry comes only from raw fixtures, real viewport
transform and DOM geometry. Never calls pickLiteCard or any renderer plan. All pointer
coordinates are CSS pixels; DPR only affects canvas backing stores and screenshots."""
from __future__ import annotations
import math, time
import phase3b_f_contract as K

# ---------------------------------------------------------------------------
# Init scripts (read-only observers; they never call production hit-testing).
# ---------------------------------------------------------------------------
PROBE_JS = r"""(() => {
  if (window.__f6 && window.__f6.__installed) return;
  const s = window.__f6 = window.__f6 || {};
  Object.assign(s, {__installed:true, active:false, timeline:[], changeFrames:[], targetMoveFrames:[], lastChangeFrame:null, lastTargetMoveFrame:null, viewSig:null, pointerDownAt:null, pointerUpAt:null, firstMoveAt:null, lastInputAt:null, longTasks:[], paints:0, targetId:null, targetMode:"dom", startRect:null, lastTargetRect:null, lastCanvasSeq:null, t0:0, _lastPaints:0});
  try { new PerformanceObserver((list) => { if (!s.active) return; for (const e of list.getEntries()) s.longTasks.push({start:e.startTime, duration:e.duration}); }).observe({entryTypes:["longtask"]}); } catch (e) {}
  try {
    const orig = CanvasRenderingContext2D.prototype.fillRect;
    if (orig && !orig.__f6) { const w = function(...a) { if (s.active) s.paints++; return orig.apply(this,a); }; w.__f6 = true; CanvasRenderingContext2D.prototype.fillRect = w; }
  } catch (e) {}
  const rectOf = (id) => { const el = document.querySelector('[data-im="card"][data-card-id="' + id + '"]'); if (!el) return null; const r = el.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; };
  const now = () => performance.now();
  const onDown = () => { if (!s.active) return; const t = now(); if (s.pointerDownAt === null) s.pointerDownAt = t; s.lastInputAt = t; };
  const onMove = () => { if (!s.active) return; const t = now(); s.lastInputAt = t; if (s.firstMoveAt === null) s.firstMoveAt = t; if (s.pointerDownAt !== null && s.pointerUpAt === null) s.lastInputAt = t; };
  const onUp = () => { if (!s.active) return; const t = now(); if (s.pointerUpAt === null) s.pointerUpAt = t; s.lastInputAt = t; };
  document.addEventListener("pointerdown", onDown, true);
  document.addEventListener("pointermove", onMove, true);
  document.addEventListener("pointerup", onUp, true);
  const tick = () => {
    if (!s.active) { s.rafId = 0; return; }
    const t = now(); s.timeline.push(t);
    const surf = document.querySelector(".board-surface");
    const viewSig = surf ? getComputedStyle(surf).transform : null;
    if (s.viewSig === null) s.viewSig = viewSig; else if (viewSig !== s.viewSig) { s.viewSig = viewSig; s.changeFrames.push(t); s.lastChangeFrame = t; }
    if (s.targetId) {
      if (s.targetMode === "dom") {
        const r = rectOf(s.targetId);
        if (r) {
          if (!s.startRect) s.startRect = r;
          else if (Math.abs(r.x - s.startRect.x) > 0.5 || Math.abs(r.y - s.startRect.y) > 0.5) {
            s.changeFrames.push(t); s.lastChangeFrame = t;
            s.targetMoveFrames.push(t); s.lastTargetMoveFrame = t;
          }
          s.lastTargetRect = r;
        }
      } else {
        // Lite (Canvas) cards get promoted to a real DOM card on pointerdown, so track BOTH the canvas
        // paint signature and the promoted DOM rect. Neither path calls production pickLiteCard.
        const r = rectOf(s.targetId);
        if (r) {
          if (!s.startRect) s.startRect = r;
          else if (Math.abs(r.x - s.startRect.x) > 0.5 || Math.abs(r.y - s.startRect.y) > 0.5) {
            s.changeFrames.push(t); s.lastChangeFrame = t;
            s.targetMoveFrames.push(t); s.lastTargetMoveFrame = t;
          }
          s.lastTargetRect = r; s.promotedToDom = true;
        }
        const c = document.querySelector('canvas[data-im="board-lite-canvas"]');
        const seq = c ? Number(c.dataset.liCardCount || 0) + ":" + s.paints : null;
        if (s.lastCanvasSeq === null) s.lastCanvasSeq = seq;
        else if (seq !== s.lastCanvasSeq) { s.changeFrames.push(t); s.lastChangeFrame = t; if (s.pointerDownAt !== null) { s.targetMoveFrames.push(t); s.lastTargetMoveFrame = t; } s.lastCanvasSeq = seq; }
      }
    } else if (s.paints !== s._lastPaints) { s.changeFrames.push(t); s.lastChangeFrame = t; s._lastPaints = s.paints; }
    s.rafId = requestAnimationFrame(tick);
  };
  s.start = (opts={}) => { Object.assign(s, {active:true, timeline:[], changeFrames:[], targetMoveFrames:[], lastChangeFrame:null, lastTargetMoveFrame:null, viewSig:null, pointerDownAt:null, pointerUpAt:null, firstMoveAt:null, lastInputAt:null, longTasks:[], paints:0, _lastPaints:0, targetId: opts.targetId || null, targetMode: opts.targetMode || "dom", startRect:null, lastTargetRect:null, lastCanvasSeq:null, t0: now()}); if (!s.rafId) s.rafId = requestAnimationFrame(tick); return s.t0; };
  s.stop = () => { s.active = false; };
  s.setTarget = (id, mode) => { s.targetId = id; s.targetMode = mode || "dom"; s.startRect = null; s.lastTargetRect = null; s.lastCanvasSeq = null; };
  s.snapshot = () => ({timeline:s.timeline.slice(), changeFrames:s.changeFrames.slice(), targetMoveFrames:s.targetMoveFrames.slice(), lastChangeFrame:s.lastChangeFrame, lastTargetMoveFrame:s.lastTargetMoveFrame, pointerDownAt:s.pointerDownAt, pointerUpAt:s.pointerUpAt, firstMoveAt:s.firstMoveAt, lastInputAt:s.lastInputAt, targetId:s.targetId, targetMode:s.targetMode, startRect:s.startRect, lastTargetRect:s.lastTargetRect, paints:s.paints, longTasks:s.longTasks.slice(), t0:s.t0, active:s.active});
})();"""

MOUNT_JS = r"""(() => {
  if (window.__fMount) return;
  const m = window.__fMount = {clickAt:null, enterVisibleAt:null, firstCardAt:null, firstPaintAt:null, stableAt:null, dataAt:null, imagesAt:null, appReadyAt:null, shellReadyAt:null, rafCount:0, error:null};
  const cardCount = () => document.querySelectorAll('[data-im="card"][data-card-id]').length;
  const liteCount = () => { const c = document.querySelector('canvas[data-im="board-lite-canvas"]'); return c ? Number(c.dataset.liCardCount || 0) : 0; };
  let lastSig = null, stable = 0;
  const frame = () => {
    m.rafCount++;
    try {
      const app = document.querySelector('[data-target-mode="interactive"], .board-shell, [data-im="interactive-stage"]');
      if (!m.appReadyAt && app) m.appReadyAt = performance.now();
      const s = document.querySelector(".board-viewport") || document.querySelector(".board-surface");
      if (s) { const r = s.getBoundingClientRect(); if (r.width > 0 && r.height > 0) { if (!m.shellReadyAt) m.shellReadyAt = performance.now(); if (m.clickAt !== null && !m.enterVisibleAt) m.enterVisibleAt = performance.now(); } }
      const cards = cardCount() + liteCount();
      if (cards > 0 && !m.firstCardAt) m.firstCardAt = performance.now();
      if (cards > 0 && m.dataAt !== null) {
        if (!m.firstPaintAt) m.firstPaintAt = performance.now();
        const imgs = [...document.images];
        if (imgs.length && imgs.every(i => i.complete && i.naturalWidth > 0)) if (!m.imagesAt) m.imagesAt = performance.now();
        const sig = cards + ":" + imgs.map(i => i.currentSrc + ":" + i.naturalWidth).join(",") + ":" + (s ? getComputedStyle(s).transform : "") + ":" + liteCount();
        if (sig === lastSig) stable++; else { stable = 0; lastSig = sig; }
        if (!m.stableAt && stable >= 3) m.stableAt = performance.now();
      } else { stable = 0; lastSig = null; }
    } catch (e) { m.error = String(e).slice(0, 200); }
    if (!m.stableAt) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
  const origFetch = window.fetch;
  window.fetch = async function(input, opts) {
    const url = typeof input === "string" ? input : (input && input.url) || String(input);
    let u; try { u = new URL(url, location.href); } catch (e) { return origFetch(input, opts); }
    if (u.pathname.includes("/api/interactive/boards/") && u.pathname.endsWith("/state") && String(opts?.method || "GET").toUpperCase() === "GET") {
      const r = await origFetch(input, opts);
      if (r && r.ok) { if (!m.dataAt) m.dataAt = performance.now(); }
      return r;
    }
    return origFetch(input, opts);
  };
})();"""

def _page(obj):
    """Accept ServedProduction-like object (.page) or raw Playwright Page."""
    return obj.page if hasattr(obj, "page") and not hasattr(obj, "goto") else obj

def prepare_probes(page_or_bp, *, mount=False):
    """Install read-only probe scripts on the loaded page and for future navigations."""
    p = _page(page_or_bp)
    try: p.add_init_script(PROBE_JS)
    except Exception: pass
    try: p.evaluate(PROBE_JS)
    except Exception: pass
    if mount:
        try: p.add_init_script(MOUNT_JS)
        except Exception: pass
        try: p.evaluate(MOUNT_JS)
        except Exception: pass
    return True

def probe_start(page_or_bp, target_id=None, target_mode="dom"):
    p = _page(page_or_bp)
    prepare_probes(p)
    p.evaluate("(o)=>{ if(window.__f6 && window.__f6.start) return window.__f6.start(o); return null; }", {"targetId": target_id, "targetMode": target_mode})

def probe_snapshot(page_or_bp):
    p = _page(page_or_bp)
    return p.evaluate("()=>{ const s=window.__f6; return s && s.snapshot ? s.snapshot() : null; }")

def wait_frames(page_or_bp, n=2):
    p = _page(page_or_bp)
    return p.evaluate("(n)=>new Promise(res=>{let i=0; const f=()=>{ if(++i>=n)res(true); else requestAnimationFrame(f); }; requestAnimationFrame(f); })", n)

def dom_card_rect(page_or_bp, card_id):
    p = _page(page_or_bp)
    return p.evaluate("""(id)=>{const e=document.querySelector('[data-im="card"][data-card-id="'+id+'"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {id,x:r.x,y:r.y,w:r.width,h:r.height};}""", card_id)

def dom_cards(page_or_bp):
    p = _page(page_or_bp)
    return p.evaluate("""()=>[...document.querySelectorAll('[data-im="card"][data-card-id]')].map(e=>{const r=e.getBoundingClientRect(); return {id:e.getAttribute("data-card-id"),x:r.x,y:r.y,w:r.width,h:r.height};})""")

def dom_geometry(page_or_bp):
    p = _page(page_or_bp)
    return p.evaluate("""()=>{const vp=document.querySelector(".board-viewport"); const surface=document.querySelector(".board-surface"); const r=vp?vp.getBoundingClientRect():null; const tr=surface?getComputedStyle(surface).transform:null; const cards=[...document.querySelectorAll('[data-im="card"][data-card-id]')].map(e=>{const r=e.getBoundingClientRect(); return {id:e.getAttribute("data-card-id"),x:r.x,y:r.y,w:r.width,h:r.height};}); const groups=[...document.querySelectorAll('[data-im="group"][data-group-id]')].map(e=>e.getAttribute("data-group-id")); const lite=document.querySelector('canvas[data-im="board-lite-canvas"]'); return {viewport:r?{left:r.left,top:r.top,width:r.width,height:r.height}:null, transform:tr, fullCards:cards, groups, litePresent:!!lite, liteCount: lite?Number(lite.dataset.liCardCount||0):0, pageErrors: (window.__fMount && window.__fMount.error) || null};}""")

def dom_view(page_or_bp):
    dom = dom_geometry(page_or_bp)
    try: tv = K.parse_surface_transform(dom.get("transform"))
    except Exception: tv = None
    return {"view": tv, "viewport": dom.get("viewport"), "dom": dom}

def wait_for_quiet(page_or_bp, *, min_after_up_ms=34, max_rounds=8):
    """Wait real rAF frames until at least ~2 frame intervals past pointerup (no fixed sleep)."""
    p = _page(page_or_bp)
    for _ in range(max_rounds):
        wait_frames(p, 2)
        snap = probe_snapshot(p) or {}
        tl = snap.get("timeline") or []; up = snap.get("pointerUpAt")
        if up is not None and tl and tl[-1] - up >= min_after_up_ms:
            return snap
        if snap.get("pointerUpAt") is None and snap.get("pointerDownAt") is not None:
            continue
    return probe_snapshot(p) or {}

def _split_from_probe(probe, *, input_trajectory_ms=None):
    """Derive split timing fields from a probe snapshot."""
    tl = list(probe.get("timeline") or [])
    down = probe.get("pointerDownAt"); up = probe.get("pointerUpAt")
    changes = list(probe.get("changeFrames") or [])
    moves = list(probe.get("targetMoveFrames") or [])
    first_change = changes[0] if changes else None
    target_move = moves[0] if moves else None
    first_input = down if down is not None else (min(tl) if tl else None)
    last_input = up if up is not None else (max(tl) if tl else None)
    # stability: after input end, first frame >= 1ms after last observed change (or input end)
    end = last_input if last_input is not None else (first_input if first_input is not None else 0.0)
    # Last observed change frame over the whole action (including after pointerup); stability cannot precede input end.
    last_change = max([x for x in (changes + moves + [probe.get("lastChangeFrame"), probe.get("lastTargetMoveFrame")]) if x is not None] + [end])
    stable_at = next((t for t in tl if t >= last_change + 1.0), max(tl) if tl else last_change)
    if stable_at < end: stable_at = next((t for t in tl if t >= end), end)
    # frame stats only up to stable plus one quiet frame; do not include idle wait frames
    interval_timeline = [t for t in tl if t <= stable_at] or tl
    fs = K.frame_stats(interval_timeline)
    out = K.split_timestamps(input_first_ms=first_input, input_last_ms=last_input, first_frame_change_ms=first_change, target_move_ms=target_move, stable_ms=stable_at, timeline_ms=interval_timeline, input_trajectory_ms=input_trajectory_ms if input_trajectory_ms is not None else ((last_input - first_input) if (first_input is not None and last_input is not None) else None))
    out["stableAtMs"] = stable_at
    out["lastInputAtMs"] = last_input
    out["pointerEventMs"] = round(up - down, 3) if (up is not None and down is not None) else None
    out["postInputToStableMs"] = out.get("inputEndToStableMs")
    out["longTasks"] = [{"startMs": round(float(x.get("startMs", x.get("start", 0))), 3), "durationMs": round(float(x.get("duration", 0)), 3)} for x in probe.get("longTasks", [])]
    out["longTaskTotalMs"] = round(sum(x["durationMs"] for x in out["longTasks"]), 3)
    out["framesTotal"] = fs["frames"]
    out["frameIntervals"] = fs["intervals"]
    out["probe"] = {"timelineCount": len(tl), "changeFrames": changes[:10], "targetMoveFrames": moves[:10], "lastChangeFrameMs": probe.get("lastChangeFrame"), "lastTargetMoveFrameMs": probe.get("lastTargetMoveFrame"), "pointerDownAtMs": down, "pointerUpAtMs": up, "paintsDuringAction": probe.get("paints"), "canvasPaintIsProxy": probe.get("targetMode") == "lite"}
    return out

def _cdp_metrics_diff(page_or_bp, before, after):
    """Convert CDP Performance.getMetrics diffs (seconds -> ms) for style/layout/script/task."""
    if not isinstance(before, dict) or not isinstance(after, dict): return None
    keys = ("RecalcStyleDuration", "LayoutDuration", "ScriptDuration", "TaskDuration", "RecalcStyleCount", "LayoutCount", "Nodes", "JSEventListeners")
    out = {}
    for k in keys:
        if k in before and k in after:
            d = float(after[k]) - float(before[k])
            out[k] = round(d * 1000.0, 3) if k.endswith("Duration") else d
    return {"styleRecalcMs": out.get("RecalcStyleDuration"), "layoutMs": out.get("LayoutDuration"), "scriptMs": out.get("ScriptDuration"), "taskMs": out.get("TaskDuration"), "recalcStyleCount": out.get("RecalcStyleCount"), "layoutCount": out.get("LayoutCount"), "rawDeltas": out, "paintMs": None, "paintNote": "Chromium Performance.getMetrics exposes layout/style/task durations; paint/raster duration is not exposed and is reported as null; paint activity is approximated by framesTotal and canvasPaint proxy, not claimed as paintMs."}

def _safe_metrics(bp):
    try:
        cdp = getattr(bp, "cdp", None)
        if cdp is None: return None
        ms = cdp.send("Performance.getMetrics")["metrics"]
        return {x["name"]: x["value"] for x in ms}
    except Exception: return None

def _state_cards(state):
    if not isinstance(state, dict): return None
    cards = state.get("cards")
    if isinstance(cards, list): return {c.get("id"): c for c in cards if isinstance(c, dict) and c.get("id") is not None}
    if isinstance(cards, dict): return cards
    return None

def verify_drag_result(*, target_id, before_state=None, after_state=None, before_view=None, after_view=None, expected_delta=None, dom_before=None, dom_after=None, view_scale=None, page_errors_before=None, page_errors_after=None):
    """Pure verification of a drag (also used by wrapper + unit tests).

    Business result requires: target formal coords moved as expected, canvas pan unchanged, no
    unexpected added/removed cards, no unexpected group membership changes, no new page errors.
    Full formal state (backend/state snapshot) is required for lite cards; DOM rect delta is
    accepted only for mounted full DOM cards and is explicitly labeled as DOM-derived."""
    reasons = []
    formal = False
    delta = None; moved = False
    if before_state is not None and after_state is not None:
        bs = _state_cards(before_state) or {}; as_ = _state_cards(after_state) or {}
        formal = True
        bt, at = bs.get(target_id), as_.get(target_id)
        if bt is None or at is None: reasons.append("target-card-missing-in-state")
        else:
            try:
                dx, dy = float(at["x"]) - float(bt["x"]), float(at["y"]) - float(bt["y"])
                delta = {"dx": round(dx, 3), "dy": round(dy, 3)}
                moved = abs(dx) > 0.5 or abs(dy) > 0.5
            except Exception: reasons.append("target-coords-not-numeric")
    elif dom_before is not None and dom_after is not None:
        try:
            dx = float(dom_after["x"]) - float(dom_before["x"]); dy = float(dom_after["y"]) - float(dom_before["y"])
            delta = {"dx": round(dx, 3), "dy": round(dy, 3), "domain": "dom-client-px"}
            moved = abs(dx) > 0.5 or abs(dy) > 0.5
            if view_scale:
                delta["formalDx"] = round(dx / float(view_scale), 3); delta["formalDy"] = round(dy / float(view_scale), 3)
                moved = abs(delta["formalDx"]) > 0.5 or abs(delta["formalDy"]) > 0.5
        except Exception: reasons.append("dom-delta-unavailable")
    else: reasons.append("no-formal-or-dom-before-after")
    if not moved: reasons.append("target-not-moved")
    matches = True
    if expected_delta is not None:
        if delta is None: matches = False
        else:
            use_dx = delta.get("formalDx", delta.get("dx")); use_dy = delta.get("formalDy", delta.get("dy"))
            matches = abs(float(use_dx) - float(expected_delta[0])) <= 4.0 and abs(float(use_dy) - float(expected_delta[1])) <= 4.0
            if not matches: reasons.append("delta-mismatch:" + str(delta) + " expected=" + str(list(expected_delta)))
    pan_ok = True
    if before_view is not None and after_view is not None:
        pv = K.verify_pan_unchanged(before_view, after_view)
        pan_ok = pv["ok"]
        if not pan_ok: reasons.append("pan-unexpectedly-changed:" + str(pv.get("delta")))
    else:
        pan_ok = False; reasons.append("missing-view-before-after")
    new_cards = []; removed_cards = []; group_ok = True
    if before_state is not None and after_state is not None:
        bs = _state_cards(before_state) or {}; as_ = _state_cards(after_state) or {}
        new_cards = sorted(set(as_) - set(bs)); removed_cards = sorted(set(bs) - set(as_))
        if new_cards or removed_cards: reasons.append("unexpected-card-set-change")
        def sig(st):
            gs = st.get("groups") or []
            return sorted((str(g.get("id")), tuple(sorted(str(x) for x in (g.get("cardIds") or g.get("cards") or g.get("members") or [])))) for g in gs if isinstance(g, dict))
        group_ok = sig(before_state) == sig(after_state)
        if not group_ok: reasons.append("unexpected-group-change")
    new_errors = []
    if page_errors_before is not None and page_errors_after is not None:
        new_errors = list(page_errors_after)[len(list(page_errors_before)):]
        if new_errors: reasons.append("new-page-errors")
    ok = bool(moved and matches and pan_ok and not new_cards and not removed_cards and group_ok and not new_errors and formal)
    if not formal and ok: ok = False
    return {"ok": ok, "targetId": target_id, "formalStateVerified": formal, "delta": delta, "moved": bool(moved), "matchesExpectedDelta": bool(matches),
            "panUnchanged": bool(pan_ok), "newCards": new_cards, "removedCards": removed_cards, "noUnexpectedNewCards": not new_cards and not removed_cards,
            "groupMembershipUnchanged": bool(group_ok), "noUnexpectedGroupChange": bool(group_ok), "newPageErrors": new_errors,
            "beforeView": before_view, "afterView": after_view, "reasons": reasons}

def measure_drag(page_or_bp, *, target_id, start_point, target_mode="dom", path=None, view=None, expected_delta=None, state_reader=None, view_reader=None, pre_move_wait_ms=40, down_wait_ms=20, step_ms=16, page_errors_reader=None):
    """Real mouse drag with input/render split + result verification.

    start_point: {"clientX","clientY"} from lite_card_client_point (T lite/full raw) or DOM
    full-card center; never from production pickLiteCard. path defaults to the legacy input
    trajectory 10 steps of (-6*i, -4*i) CSS px. state_reader/view_reader should read formal
    board state and rendered view (compatible objects); they run BEFORE and AFTER timing only.
    Returns ok=True only when verify_drag_result passes on formal state and pan unchanged."""
    p = _page(page_or_bp)
    prepare_probes(p)
    if not start_point: return {"ok": False, "kind": "dragCard", "error": "missing-start-point", "targetId": target_id}
    sx = float(start_point.get("clientX", start_point.get("x"))); sy = float(start_point.get("clientY", start_point.get("y")))
    steps = path or [(-6.0 * i, -4.0 * i) for i in range(1, 11)]
    errors_before = list(page_errors_reader()) if callable(page_errors_reader) else (list(getattr(page_or_bp, "page_errors", [])) if hasattr(page_or_bp, "page_errors") else None)
    before_state = state_reader() if callable(state_reader) else state_reader
    before_view_pack = view_reader() if callable(view_reader) else view_reader
    before_view = before_view_pack.get("view") if isinstance(before_view_pack, dict) and "view" in before_view_pack else before_view_pack
    dom_before = dom_card_rect(p, target_id) if target_mode == "dom" else None
    metrics_before = _safe_metrics(page_or_bp)
    probe_start(p, target_id, target_mode)
    wall0 = time.perf_counter()
    p.mouse.move(sx, sy); p.wait_for_timeout(pre_move_wait_ms)
    p.mouse.down(); p.wait_for_timeout(down_wait_ms)
    t_input0 = time.perf_counter()
    for dx, dy in steps:
        p.mouse.move(sx + dx, sy + dy)
        p.wait_for_timeout(step_ms)
    p.mouse.up()
    t_input1 = time.perf_counter()
    wait_for_quiet(p)
    probe = probe_snapshot(p) or {}
    # stop rAF recorder only after stable observed (avoids idle instrumentation)
    try: p.evaluate("()=>{window.__f6 && window.__f6.stop && window.__f6.stop();}")
    except Exception: pass
    metrics_after = _safe_metrics(page_or_bp)
    dom_after = dom_card_rect(p, target_id) if target_mode == "dom" else None
    # Stabilization window (no script sleep): UI persistence is async; wait real rAF frames until reader-reported
    # state shows the drag and DOM has settled. Timing fields were captured at input end (before this wait), so
    # persistence/readback latency never inflates the input/render measurements.
    after_state = state_reader() if callable(state_reader) else state_reader
    if callable(state_reader):
        deadline_frames = 120
        for _ in range(deadline_frames):
            wait_frames(p, 1)
            st = state_reader()
            sc = _state_cards(st) or {}
            t0c = (_state_cards(before_state) or {}).get(target_id) if before_state is not None else None
            tc = sc.get(target_id)
            if tc is not None and t0c is not None:
                try:
                    if abs(float(tc.get("x", 0)) - float(t0c.get("x", 0))) > 0.5 or abs(float(tc.get("y", 0)) - float(t0c.get("y", 0))) > 0.5:
                        after_state = st
                        # one more quiet frame to let persistence settle
                        wait_frames(p, 1)
                        after_state = state_reader()
                        break
                except Exception: pass
            after_state = st
    after_view_pack = view_reader() if callable(view_reader) else view_reader
    after_view = after_view_pack.get("view") if isinstance(after_view_pack, dict) and "view" in after_view_pack else after_view_pack
    errors_after = list(page_errors_reader()) if callable(page_errors_reader) else (list(getattr(page_or_bp, "page_errors", [])) if hasattr(page_or_bp, "page_errors") else None)
    view_scale = (before_view or {}).get("scale") if isinstance(before_view, dict) else None
    verification = verify_drag_result(target_id=target_id, before_state=before_state, after_state=after_state, before_view=before_view, after_view=after_view, expected_delta=expected_delta, dom_before=dom_before, dom_after=dom_after, view_scale=view_scale, page_errors_before=errors_before, page_errors_after=errors_after)
    split = _split_from_probe(probe, input_trajectory_ms=(t_input1 - t_input0) * 1000.0)
    perf = _cdp_metrics_diff(page_or_bp, metrics_before, metrics_after)
    out = {"ok": bool(verification["ok"]), "kind": "dragCard", "targetId": target_id, "targetMode": target_mode, "startPoint": {"clientX": sx, "clientY": sy}, "driverWallMs": round((t_input1 - wall0) * 1000.0, 3), "inputTrajectoryMs": round((t_input1 - t_input0) * 1000.0, 3), "driverTrajectoryNote": "driverWallMs = script wall from mouse.move(start) through pre-move wait, mouse.down, mouse-down wait, 10 move steps and mouse.up; includes only input dispatch/trajectory and script pacing, no post-input wait. inputTrajectoryMs = move phase only (first move to pointerup). pointerEventMs (split) = actual in-page pointerdown->pointerup. The SAME legacy input trajectory/steps and waits is used for S/T/B comparisons; do not change speeds to manufacture improvement.", "steps": len(steps), "desiredClientDelta": {"dx": sum(dx for dx, _ in steps), "dy": sum(dy for _, dy in steps)}, "split": split, "perf": perf, "domBefore": dom_before, "domAfter": dom_after, "verification": verification}
    return out

def verify_view_action(kind, before_view, after_view, before_state=None, after_state=None, raw_cards=None, viewport=None, expected_visible=None, page_errors_before=None, page_errors_after=None):
    """Pure view-result verification for pan/zoom/viewAll. No event -> ok=True."""
    reasons = []
    ok = False
    if not isinstance(before_view, dict) or not isinstance(after_view, dict):
        return {"ok": False, "kind": kind, "reasons": ["missing-view-before-after"]}
    if kind == "pan":
        ch = abs(float(after_view.get("x", 0)) - float(before_view.get("x", 0))) > 0.01 or abs(float(after_view.get("y", 0)) - float(before_view.get("y", 0))) > 0.01
        same_scale = abs(float(after_view.get("scale", 1)) - float(before_view.get("scale", 1))) <= 1e-6
        ok = bool(ch and same_scale)
        if not ch: reasons.append("pan-offset-not-changed")
        if not same_scale: reasons.append("pan-unexpected-scale-change")
    elif kind == "zoom":
        ch = abs(float(after_view.get("scale", 1)) - float(before_view.get("scale", 1))) > 0.001
        ok = bool(ch)
        if not ch: reasons.append("zoom-scale-not-changed")
    elif kind == "viewAll":
        ch = abs(float(after_view.get("x", 0)) - float(before_view.get("x", 0))) > 0.01 or abs(float(after_view.get("y", 0)) - float(before_view.get("y", 0))) > 0.01 or abs(float(after_view.get("scale", 1)) - float(before_view.get("scale", 1))) > 0.001
        ok = bool(ch)
        if not ch: reasons.append("viewall-view-not-changed")
    new_cards = []; removed = []
    if before_state is not None and after_state is not None:
        bs = _state_cards(before_state) or {}; as_ = _state_cards(after_state) or {}
        new_cards = sorted(set(as_) - set(bs)); removed = sorted(set(bs) - set(as_))
        if new_cards or removed: reasons.append("unexpected-card-set-change"); ok = False
    new_errors = []
    if page_errors_before is not None and page_errors_after is not None:
        new_errors = list(page_errors_after)[len(list(page_errors_before)):]
        if new_errors: reasons.append("new-page-errors"); ok = False
    out = {"ok": bool(ok), "kind": kind, "viewBefore": before_view, "viewAfter": after_view, "newCards": new_cards, "removedCards": removed, "newPageErrors": new_errors, "reasons": reasons}
    # viewAll: verify legal objects entered the view (expected visible from raw dataset + real view size, independent).
    if kind == "viewAll" and raw_cards is not None and viewport is not None:
        try:
            s = float(after_view.get("scale", 1)); x, y = float(after_view.get("x", 0)), float(after_view.get("y", 0))
            w = float(viewport.get("width", viewport.get("w", 0))) / s; h = float(viewport.get("height", viewport.get("h", 0))) / s
            left, top = -x / s, -y / s
            def inside(c):
                try:
                    cx, cy, cw, chh = float(c["x"]), float(c["y"]), float(c["w"]), float(c["h"]); return cw > 0 and chh > 0 and cx < left + w and cx + cw > left and cy < top + h and cy + chh > top
                except Exception: return False
            visible_ids = [c["id"] for c in raw_cards if inside(c)]
            out["visibleIdsAfterViewAll"] = visible_ids[:60]; out["visibleCountAfterViewAll"] = len(visible_ids)
            out["legalObjectsInView"] = len(visible_ids) > 0
            if not visible_ids: out["ok"] = False; out["reasons"] = out.get("reasons", []) + ["no-legal-object-in-view"]
            if expected_visible is not None: out["expectedVisible"] = expected_visible; out["matchesExpectedVisible"] = (len(visible_ids) >= int(expected_visible)) if isinstance(expected_visible, (int, float)) else None
        except Exception as ex: out["viewAllCheckError"] = str(ex)[:160]
    return out

def measure_view_action(page_or_bp, kind, *, start_point=None, raw_cards=None, expected_delta=None, state_reader=None, view_reader=None, path=None, zoom_steps=6, zoom_delta=-120, expected_visible=None, page_errors_reader=None, settle_min_ms=34):
    """Real pointer/wheel action for pan/zoom/viewAll with timing split + result verification.

    All use page.mouse.move/down/up/click/wheel. Timing region has no screenshots/heap/logs.
    ok is set only by verify_view_action / verify_drag_result on measured view and state."""
    p = _page(page_or_bp)
    prepare_probes(p)
    errors_before = list(page_errors_reader()) if callable(page_errors_reader) else (list(getattr(page_or_bp, "page_errors", [])) if hasattr(page_or_bp, "page_errors") else None)
    before_state = state_reader() if callable(state_reader) else state_reader
    before_pack = view_reader() if callable(view_reader) else view_reader
    before_view = before_pack.get("view") if isinstance(before_pack, dict) and "view" in before_pack else before_pack
    if before_view is None:
        vp = dom_view(p); before_view = vp.get("view") or {"x": 0.0, "y": 0.0, "scale": 1.0}
    viewport = (before_pack.get("viewport") if isinstance(before_pack, dict) else None) or dom_view(p).get("viewport") or {}
    pt = start_point
    if pt is None and kind in ("pan", "zoom"):
        pt = p.evaluate("""()=>{const vp=document.querySelector(".board-viewport"); if(!vp)return null; const r=vp.getBoundingClientRect(); for(let y=r.top+6;y<r.bottom-6;y+=6){for(let x=r.left+6;x<r.right-6;x+=6){const e=document.elementFromPoint(x,y); if(e===vp||(e&&e.classList&&e.classList.contains("board-surface")))return {x,y};}} return null;}""")
    if pt is None and kind == "viewAll":
        pt = p.evaluate("""()=>{const e=document.querySelector('[data-im="view-all"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}""")
    if not pt: return {"ok": False, "kind": kind, "error": "target-point-not-found"}
    px = float(pt.get("clientX", pt.get("x"))); py = float(pt.get("clientY", pt.get("y")))
    metrics_before = _safe_metrics(page_or_bp)
    probe_start(p, None, "dom")
    t0 = time.perf_counter()
    if kind == "pan":
        steps = path or [(11.25 * i, 6.875 * i) for i in range(1, 9)]
        p.mouse.move(px, py); p.wait_for_timeout(40); p.mouse.down(); p.wait_for_timeout(20)
        for dx, dy in steps: p.mouse.move(px + dx, py + dy); p.wait_for_timeout(16)
        p.mouse.up()
    elif kind == "zoom":
        p.mouse.move(px, py); p.wait_for_timeout(60)
        for _ in range(zoom_steps): p.mouse.wheel(0, zoom_delta); p.wait_for_timeout(30)
    elif kind == "viewAll":
        p.mouse.click(px, py)
    else: return {"ok": False, "kind": kind, "error": "unsupported-kind"}
    t1 = time.perf_counter()
    # For zoom/viewAll there is no pointerup; wait until rAF timeline shows changes + quiet frames without fixed sleep.
    if kind != "pan":
        for _ in range(16):
            wait_frames(p, 2)
            snap = probe_snapshot(p) or {}; tl = snap.get("timeline") or []
            if callable(view_reader):
                pk = view_reader(); v = pk.get("view") if isinstance(pk, dict) and "view" in pk else pk
                if v is not None:
                    try:
                        changed = abs(float(v.get("x", 0)) - float(before_view.get("x", 0))) > 0.01 or abs(float(v.get("y", 0)) - float(before_view.get("y", 0))) > 0.01 or abs(float(v.get("scale", 1)) - float(before_view.get("scale", 1))) > 0.001
                    except Exception: changed = False
                    if changed and len(tl) >= 3: break
            elif len(tl) >= 4: break
    else:
        wait_for_quiet(p, min_after_up_ms=settle_min_ms)
    probe = probe_snapshot(p) or {}
    try: p.evaluate("()=>{window.__f6 && window.__f6.stop && window.__f6.stop();}")
    except Exception: pass
    metrics_after = _safe_metrics(page_or_bp)
    after_pack = view_reader() if callable(view_reader) else view_reader
    after_view = after_pack.get("view") if isinstance(after_pack, dict) and "view" in after_pack else after_pack
    if after_view is None:
        vp = dom_view(p); after_view = vp.get("view") or {"x": 0.0, "y": 0.0, "scale": 1.0}
    after_state = state_reader() if callable(state_reader) else state_reader
    errors_after = list(page_errors_reader()) if callable(page_errors_reader) else (list(getattr(page_or_bp, "page_errors", [])) if hasattr(page_or_bp, "page_errors") else None)
    ver = verify_view_action(kind, before_view, after_view, before_state=before_state, after_state=after_state, raw_cards=raw_cards, viewport=viewport, expected_visible=expected_visible, page_errors_before=errors_before, page_errors_after=errors_after)
    split = _split_from_probe(probe, input_trajectory_ms=(t1 - t0) * 1000.0)
    perf = _cdp_metrics_diff(page_or_bp, metrics_before, metrics_after)
    # If a pan occurred, verify the canvas view actually panned (already in ver). For zoom/action, also count frames.
    out = {"ok": bool(ver["ok"] and split.get("framesTotal", 0) > 0), "kind": kind, "targetPoint": {"clientX": px, "clientY": py}, "driverWallMs": round((t1 - t0) * 1000.0, 3), "inputTrajectoryMs": round((t1 - t0) * 1000.0, 3), "split": split, "perf": perf, "verification": ver, "beforeView": before_view, "afterView": after_view}
    if not split.get("framesTotal", 0): out["reason"] = "no-raf-frames-recorded"
    return out

def mount_metrics_from_observer(m, *, image_expected=False, click_at_ms=None):
    """Pure conversion of init observer timestamps into the split mount metrics."""
    click = click_at_ms if click_at_ms is not None else m.get("clickAt")
    # timeline is page performance.now(): navigation start is 0. appStartupMs = first app-ready/shell time before click.
    boot = m.get("appReadyAt") if m.get("appReadyAt") is not None else m.get("shellReadyAt")
    if click is not None and boot is not None and boot > click: boot = None
    metrics = K.mount_metric_breakdown(clickAtMs=click, enterVisibleAtMs=m.get("enterVisibleAt"), dataReadyAtMs=m.get("dataAt"), firstPaintAtMs=m.get("firstPaintAt"), stableAtMs=m.get("stableAt"), appNavigationStartMs=0.0, bootAtMs=boot, imageReadyAtMs=(m.get("imagesAt") if image_expected else None))
    metrics["imageExpected"] = bool(image_expected); metrics["imageReadyApplicable"] = bool(image_expected)
    metrics["observer"] = m
    metrics["appStartupBoundary"] = "page performance.now()=0 at navigation start (browser already launched/context created/navigation done outside this metric) -> first app-ready/shell DOM before clicking interactive mode; excludes browser process launch, context creation, page.goto wall time, fixed script sleep, screenshots, heap, logs, digest summary, per-object assertions and extra perf probes."
    metrics["boardEnterBoundary"] = "click pointerdown timestamp in page clock -> .board-viewport/.board-surface non-zero rect (interactive stage visible)"
    metrics["boardFirstPaintBoundary"] = "click -> first rAF frame where raw visible cards (DOM or Canvas lite) are mounted and board state GET has returned"
    metrics["boardStableBoundary"] = "click -> 3 consecutive rAF frames with unchanged card count/content/image/transform signature"
    metrics["boardDataReadyBoundary"] = "first successful board state GET response timestamp -> boardFirstPaintAt (visible cards correctly displayed)"
    metrics["imageReadyBoundary"] = "click -> all <img> elements complete with naturalWidth>0; null when fixture has no images or image_expected=False (never fabricated)"
    if not image_expected: metrics["imageReadyMs"] = None
    return metrics

def measure_enter_board(page_or_bp, *, mode_selector='[data-target-mode="interactive"]', image_expected=False, timeout_ms=30000):
    """Real mouse click into interactive mode, then wait rAF-stable board; return split mount metrics.

    Page must have been opened on the app main view with MOUNT_JS installed before navigation
    (use prepare_probes(page, mount=True) before goto). Timing stops before any correctness
    assertions/screenshots/heaps/logs. Correctness is a separate later call."""
    p = _page(page_or_bp)
    prepare_probes(p, mount=True)
    p.wait_for_function("(sel)=>{const e=document.querySelector(sel); if(!e)return false; const r=e.getBoundingClientRect(); return r.width>0&&r.height>0;}", arg=mode_selector, timeout=timeout_ms)
    pt = p.evaluate("(sel)=>{const e=document.querySelector(sel); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}", mode_selector)
    # mark click right before real mouse input so observer timestamps include pointer dispatch latency
    p.evaluate("()=>{ if(window.__fMount) { window.__fMount.clickAt=null; window.__fMount.exactClickAt = null; } }")
    p.mouse.move(pt["x"], pt["y"])
    # capture click timestamp inside page with a one-shot capture listener when the mouse click lands on button
    p.evaluate("()=>{ if(window.__fMount && !window.__fMount.__clickCapture) { window.__fMount.__clickCapture = true; document.addEventListener('pointerdown', function h(e){ if(window.__fMount && window.__fMount.exactClickAt === null) window.__fMount.exactClickAt = performance.now(); }, true); } }")
    p.mouse.click(pt["x"], pt["y"])
    p.evaluate("()=>{ if(window.__fMount && window.__fMount.clickAt === null) window.__fMount.clickAt = window.__fMount.exactClickAt !== null ? window.__fMount.exactClickAt : performance.now(); }")
    click_at = p.evaluate("()=>window.__fMount ? window.__fMount.clickAt : null")
    p.wait_for_function("()=>window.__fMount && window.__fMount.stableAt !== null", timeout=timeout_ms, polling="raf")
    m = p.evaluate("()=>({...window.__fMount})")
    m["clickAt"] = click_at
    metrics = mount_metrics_from_observer(m, image_expected=image_expected, click_at_ms=click_at)
    metrics["clickPoint"] = pt
    return metrics

def board_correctness(page_or_bp, raw_cards, *, fallback_view=None):
    """Post-timing correctness helper: expected visible from raw dataset + measured DOM view."""
    p = _page(page_or_bp)
    dom = dom_geometry(p); vp = dom.get("viewport") or {}
    try: tv = K.parse_surface_transform(dom.get("transform"))
    except Exception: tv = fallback_view or {"x": 0.0, "y": 0.0, "scale": 1.0}
    s = float(tv["scale"]); left = -float(tv["x"]) / s; top = -float(tv["y"]) / s; w = float(vp.get("width", 0)) / s; h = float(vp.get("height", 0)) / s
    def inside(c):
        try: x, y, cw, ch = float(c["x"]), float(c["y"]), float(c["w"]), float(c["h"]); return cw > 0 and ch > 0 and x < left + w and x + cw > left and y < top + h and y + ch > top
        except Exception: return False
    exp = [c["id"] for c in raw_cards if inside(c)]
    dom_ids = [c["id"] for c in dom.get("fullCards", [])]
    return {"expectedVisibleIds": exp, "expectedVisible": len(exp), "domMountedIds": dom_ids, "domMounted": len(dom_ids), "worldView": {"left": left, "top": top, "width": w, "height": h}, "geometry": dom}
