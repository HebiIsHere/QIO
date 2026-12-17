# -*- coding: utf-8 -*-
"""Agent D R6 test-side measurement contract (pure logic + Playwright wrappers).

No production QIO imports; expected values are derived only from raw fixtures,
viewport transforms and DOM geometry. This module never calls pickLiteCard or any
renderer plan. Coordinates use the frozen formula:
  clientX = viewportRect.left + view.x + (card.x + card.w * 0.5) * view.scale
  clientY = viewportRect.top  + view.y + (card.y + card.h * 0.5) * view.scale
All client coordinates are CSS pixels (Playwright mouse APIs take CSS pixels even when
devicePixelRatio != 1). Device-pixel values are exposed separately for DPR audits."""
from __future__ import annotations
import math, re, time, statistics

# Frozen page geometry used by board fixtures (kept explicit so tests can audit it).
CSS_PX_PER_DEVICE_PX_NOTE = "Playwright mouse/click coordinates are CSS pixels; DPR only affects canvas backing stores and screenshot pixel sampling."
EDGE_MARGIN_PX = 8.0

def lite_card_client_point(card, view, viewport_rect, *, dpr=1.0, safe_area=None, toolbar_rects=None, exclude_rects=None, prefer=None, fraction=None):
    """Compute the unified client CSS point for a raw (DOM or Canvas lite) card.

    card: raw dataset card with numeric x,y,w,h and id. view: {x,y,scale}.
    viewport_rect: DOMRect-like {left,top,width,height} for `.board-viewport`.
    Returns the exact formula point, in-viewport flags, optional safe-area variants,
    and a list of blockers from toolbar/exclude/layout rectangles. Does not inspect
    production hit testing. `safe_area` defaults to viewport inset by EDGE_MARGIN_PX.
    `toolbar_rects` / `exclude_rects`: client CSS rects; `prefer` may be "center"
    (default) or "top-left" (edge probing); blockers are still reported."""
    out = {"cardId": card.get("id"), "valid": False, "reasons": [],
           "formula": "viewportRect.left + view.x + (card.x + card.w*0.5) * view.scale",
           "formulaY": "viewportRect.top + view.y + (card.y + card.h*0.5) * view.scale"}
    try:
        cx, cy, cw, ch = (float(card[k]) for k in ("x", "y", "w", "h"))
        vx, vy, scale = float(view["x"]), float(view["y"]), float(view["scale"])
        left, top = float(viewport_rect["left"]), float(viewport_rect["top"])
        vw, vh = float(viewport_rect.get("width", viewport_rect.get("w", 0))), float(viewport_rect.get("height", viewport_rect.get("h", 0)))
        dpr = float(dpr or 1.0)
    except (KeyError, TypeError, ValueError) as ex:
        out["reasons"].append("bad-input:" + str(ex)[:120]); return out
    vals = [cx, cy, cw, ch, vx, vy, scale, left, top, vw, vh, dpr]
    if not all(math.isfinite(v) for v in vals) or cw <= 0 or ch <= 0 or scale <= 0 or vw <= 0 or vh <= 0 or dpr <= 0:
        out["reasons"].append("non-finite-or-non-positive-geometry"); return out
    if fraction is not None:
        fx, fy = float(fraction[0]), float(fraction[1]); chosen = "fraction(%s,%s)" % (fx, fy)
    elif prefer == "top-left":
        fx, fy = 0.0, 0.0; chosen = "top-left"
    else:
        fx, fy = 0.5, 0.5; chosen = "center"
    px, py = left + vx + (cx + cw * fx) * scale, top + vy + (cy + ch * fy) * scale
    right, bottom = left + vw, top + vh
    sa = safe_area or {"left": left + EDGE_MARGIN_PX, "top": top + EDGE_MARGIN_PX, "right": right - EDGE_MARGIN_PX, "bottom": bottom - EDGE_MARGIN_PX}
    inside = (px > left and px < right and py > top and py < bottom)
    in_safe = (px >= sa.get("left", left) and px <= sa.get("right", right) and py >= sa.get("top", top) and py <= sa.get("bottom", bottom))
    blockers = []
    for item in list(toolbar_rects or []):
        if isinstance(item, dict): label, rect = item.get("label", "toolbar"), item
        else: label, rect = item
        if rect is None: continue
        rl, rt = float(rect["left"]), float(rect["top"]); rr, rb = rl + float(rect.get("width", rect.get("w", 0))), rt + float(rect.get("height", rect.get("h", 0)))
        if rl <= px <= rr and rt <= py <= rb: blockers.append({"kind": "toolbar", "label": label})
    for rect in list(exclude_rects or []):
        if rect is None: continue
        rl, rt, rr, rb = float(rect["left"]), float(rect["top"]), float(rect["left"]) + float(rect.get("width", rect.get("w", 0))), float(rect["top"]) + float(rect.get("height", rect.get("h", 0)))
        if rl <= px <= rr and rt <= py <= rb: blockers.append({"kind": rect.get("kind", "exclude"), "label": rect.get("label")})
    if not inside: out["reasons"].append("outside-viewport")
    if inside and not in_safe: out["reasons"].append("outside-safe-area")
    if blockers: out["reasons"].append("blocked:" + ",".join(str(b.get("label") or b["kind"]) for b in blockers))
    out.update({"valid": bool(inside and in_safe and not blockers), "clientX": px, "clientY": py,
                "cssPx": {"x": px, "y": py}, "devicePx": {"x": px * dpr, "y": py * dpr},
                "devicePixelRatio": dpr, "insideViewport": bool(inside), "insideSafeArea": bool(in_safe),
                "blockers": blockers, "cardRectClient": {"left": left + vx + cx * scale, "top": top + vy + cy * scale, "width": cw * scale, "height": ch * scale},
                "viewportRect": {"left": left, "top": top, "width": vw, "height": vh},
                "chosenPoint": chosen, "pointInCardFraction": {"fx": fx, "fy": fy}, "transform": {"x": vx, "y": vy, "scale": scale}})
    return out

def dom_card_rects_by_id(snapshot_or_dom_cards):
    """Map id -> client rect from an observer snapshot (fullCards or frames)."""
    rows = snapshot_or_dom_cards or []
    if isinstance(rows, dict): rows = rows.get("fullCards") or rows.get("frames") or []
    out = {}
    if isinstance(rows, dict):
        for k, v in rows.items():
            if isinstance(v, dict): out[k] = v
        return out
    for r in rows:
        if isinstance(r, dict) and r.get("id") is not None: out[r["id"]] = r
    return out

def dom_card_client_point(snapshot, card_id, *, toolbar_rects=None, exclude_rects=None):
    """Independent point from REAL DOM geometry (bounding rect) for an actually mounted card."""
    cards = dom_card_rects_by_id(snapshot.get("fullCards") if isinstance(snapshot, dict) else snapshot)
    r = cards.get(card_id)
    if not r: return {"valid": False, "reasons": ["dom-card-not-mounted"], "cardId": card_id}
    x, y = float(r["x"]) + float(r["w"]) * 0.5, float(r["y"]) + float(r["h"]) * 0.5
    out = {"valid": True, "cardId": card_id, "clientX": x, "clientY": y, "source": "dom-bounding-rect-center", "domRect": r, "reasons": []}
    return out

def parse_surface_transform(transform):
    """Parse CSS computed `matrix(a,b,c,d,e,f)` translate+scale -> {scale,x,y}; raises on degenerate."""
    m = re.fullmatch(r"\s*matrix\(([^)]+)\)\s*", str(transform or ""))
    if not m: raise ValueError("not a 2D matrix: %r" % (transform,))
    p = [float(x) for x in m.group(1).split(",")]
    if len(p) != 6 or not all(math.isfinite(v) for v in p) or p[0] <= 0 or abs(p[0] - p[3]) > 1e-6:
        raise ValueError("not translate+scale matrix: %r" % (transform,))
    return {"scale": p[0], "x": p[4], "y": p[5]}

def resolved_view_from_dom(snapshot, fallback_view):
    """Actual rendered CSS view + viewport rect from DOM snapshot; fallback only if absent."""
    vp = snapshot.get("viewport") or snapshot.get("vp") or {}
    vr = {"left": float(vp.get("x", vp.get("left", 0))), "top": float(vp.get("y", vp.get("top", 0))), "width": float(vp.get("w", vp.get("width", 0))), "height": float(vp.get("h", vp.get("height", 0)))}
    try:
        tr = parse_surface_transform(snapshot.get("transform"))
        return {"left": vr["left"], "top": vr["top"], "width": vr["width"], "height": vr["height"]}, {"x": tr["x"], "y": tr["y"], "scale": tr["scale"]}, "dom-surface-transform"
    except Exception:
        fv = fallback_view or {}
        return vr, {"x": float(fv.get("x", 0)), "y": float(fv.get("y", 0)), "scale": float(fv.get("scale", 1))}, "fallback-view"

def verify_card_move(before, after, *, target_id, min_delta_px=1.0, expected_delta=None, tolerance_px=1.5):
    """Business verification for drag: target card formal coordinates changed as expected."""
    ok = bool(before and after and after.get("id") == target_id)
    dx = (float(after["x"]) - float(before["x"])) if ok else None
    dy = (float(after["y"]) - float(before["y"])) if ok else None
    moved = bool(ok and (abs(dx) > min_delta_px or abs(dy) > min_delta_px))
    expected_ok = True
    if expected_delta is not None and ok:
        expected_ok = abs(dx - float(expected_delta[0])) <= tolerance_px and abs(dy - float(expected_delta[1])) <= tolerance_px
    return {"targetId": target_id, "before": before, "after": after, "deltaFormalPx": {"dx": dx, "dy": dy}, "moved": moved,
            "expectedDelta": list(expected_delta) if expected_delta is not None else None, "matchesExpectedDelta": expected_ok,
            "ok": bool(ok and moved and expected_ok)}

def verify_pan_unchanged(view_before, view_after, *, tolerance_px=0.75):
    """Dragging a card must not move the canvas viewport."""
    try:
        dx = abs(float(view_after["x"]) - float(view_before["x"])); dy = abs(float(view_after["y"]) - float(view_before["y"])); ds = abs(float(view_after["scale"]) - float(view_before["scale"]))
        return {"ok": bool(dx <= tolerance_px and dy <= tolerance_px and ds <= 1e-6), "delta": {"dx": dx, "dy": dy, "dScale": ds}, "before": view_before, "after": view_after}
    except Exception as ex: return {"ok": False, "error": str(ex)[:160]}

def verify_business_result(before_state, after_state, *, before_view, after_view, target_id, expected_delta=None, expected_view_change=True, allow_new_card_ids=(), allow_group_changes=False):
    """Compare backend-state/dataset snapshots before/after a real pointer action.

    Requires: target coordinate change (for drag), canvas pan unchanged (for drag), no
    unexpected added cards, no unexpected group membership changes. Scale/pan success
    requires actual view change. No internal store method is called."""
    bs, as_ = before_state or {}, after_state or {}
    bcards = {c["id"]: c for c in bs.get("cards", []) if isinstance(c, dict) and c.get("id") is not None}
    acards = {c["id"]: c for c in as_.get("cards", []) if isinstance(c, dict) and c.get("id") is not None}
    added = sorted(set(acards) - set(bcards) - set(allow_new_card_ids))
    removed = sorted(set(bcards) - set(acards))
    btarget, atarget = bcards.get(target_id), acards.get(target_id)
    target_ok = btarget is not None and atarget is not None
    delta = None; moved = False; matches = True
    if target_ok:
        dx, dy = float(atarget.get("x", 0)) - float(btarget.get("x", 0)), float(atarget.get("y", 0)) - float(btarget.get("y", 0))
        delta = {"dx": dx, "dy": dy}; moved = abs(dx) > 1.0 or abs(dy) > 1.0
        if expected_delta is not None: matches = abs(dx - float(expected_delta[0])) <= 3.0 and abs(dy - float(expected_delta[1])) <= 3.0
    bview = before_view or {}; aview = after_view or {}
    try:
        view_changed = abs(float(aview.get("x", 0)) - float(bview.get("x", 0))) > 0.01 or abs(float(aview.get("y", 0)) - float(bview.get("y", 0))) > 0.01 or abs(float(aview.get("scale", 1)) - float(bview.get("scale", 1))) > 1e-4
    except Exception: view_changed = False
    view_unchanged = not view_changed
    def group_sig(st):
        groups = st.get("groups", [])
        return sorted((str(g.get("id")), tuple(sorted(str(x) for x in (g.get("cardIds") or g.get("cards") or g.get("members") or [])))) for g in groups if isinstance(g, dict))
    group_same = group_sig(bs) == group_sig(as_)
    group_ok = bool(group_same or allow_group_changes)
    return {"targetId": target_id, "targetPresent": target_ok, "deltaFormalPx": delta, "targetMoved": bool(moved and target_ok),
            "matchesExpectedDelta": bool(matches), "viewChanged": bool(view_changed), "viewUnchanged": bool(view_unchanged),
            "addedCards": added, "removedCards": removed, "noUnexpectedNewCards": not added and not removed,
            "groupMembershipUnchanged": bool(group_same), "noUnexpectedGroupChange": group_ok,
            "ok": bool(target_ok and moved and matches and view_unchanged and not added and not removed and group_ok)}

def frame_stats(timeline_ms):
    """Frame interval stats from rAF timestamps (absolute performance.now ms)."""
    t = sorted(float(x) for x in timeline_ms if isinstance(x, (int, float)) and math.isfinite(x))
    d = [round(t[i] - t[i - 1], 3) for i in range(1, len(t))]
    def pct(vals, p):
        if not vals: return None
        s = sorted(vals); k = (len(s) - 1) * p; f = int(math.floor(k)); c = min(f + 1, len(s) - 1); return round(s[f] + (s[c] - s[f]) * (k - f), 3)
    return {"intervals": d, "frames": len(t), "maxFrameGapMs": max(d) if d else None, "frameIntervalP50Ms": pct(d, 0.5), "frameIntervalP95Ms": pct(d, 0.95),
            "framesOver33": sum(1 for x in d if x > 33.0), "framesOver50": sum(1 for x in d if x > 50.0), "framesOver100": sum(1 for x in d if x > 100.0)}

def split_timestamps(input_first_ms, input_last_ms, first_frame_change_ms, target_move_ms, stable_ms, timeline_ms, input_trajectory_ms):
    """Decompose input vs rendering for a drag using absolute performance.now timestamps."""
    def diff(a, b): return round(float(b) - float(a), 3) if a is not None and b is not None else None
    s = frame_stats(timeline_ms)
    out = {"inputTrajectoryMs": (round(float(input_trajectory_ms), 3) if input_trajectory_ms is not None else None), "firstInputAtMs": input_first_ms, "inputEndAtMs": input_last_ms,
           "firstInputToFirstFrameChangeMs": diff(input_first_ms, first_frame_change_ms),
           "firstInputToTargetCardMoveMs": diff(input_first_ms, target_move_ms),
           "inputEndToStableMs": diff(input_last_ms, stable_ms),
           "maxFrameGapMs": s["maxFrameGapMs"], "frameIntervalP50Ms": s["frameIntervalP50Ms"], "frameIntervalP95Ms": s["frameIntervalP95Ms"],
           "framesOver33": s["framesOver33"], "framesOver50": s["framesOver50"], "framesOver100": s["framesOver100"],
           "frames": s["frames"], "frameIntervals": s["intervals"]}
    return out

def mount_metric_breakdown(*, clickAtMs, enterVisibleAtMs, dataReadyAtMs, firstPaintAtMs, stableAtMs, appNavigationStartMs=None, bootAtMs=None, firstContentfulPaintAtMs=None, imageReadyAtMs=None):
    """Compute the split first-mount metrics with explicit boundaries.

    boardEnterMs = click -> panel visible; boardFirstPaintMs = click -> first board frame;
    boardStableMs = click -> stable interactive; boardDataReadyToPaintMs = first data -> painted;
    imageReadyMs = click -> images ready (only when the fixture has images, otherwise None).
    appStartupMs = navigation/process start -> app interactive (if boot boundary known)."""
    def d(a, b): return round(float(b) - float(a), 3) if a is not None and b is not None else None
    return {"appStartupMs": d(appNavigationStartMs, bootAtMs), "boardEnterMs": d(clickAtMs, enterVisibleAtMs),
            "boardFirstPaintMs": d(clickAtMs, firstPaintAtMs), "boardStableMs": d(clickAtMs, stableAtMs),
            "boardDataReadyToPaintMs": d(dataReadyAtMs, firstPaintAtMs), "imageReadyMs": d(clickAtMs, imageReadyAtMs),
            "boundaries": {"clickAtMs": clickAtMs, "enterVisibleAtMs": enterVisibleAtMs, "dataReadyAtMs": dataReadyAtMs, "firstPaintAtMs": firstPaintAtMs, "stableAtMs": stableAtMs, "appNavigationStartMs": appNavigationStartMs, "bootAtMs": bootAtMs, "imageReadyAtMs": imageReadyAtMs, "firstContentfulPaintAtMs": firstContentfulPaintAtMs},
            "excludedFromTiming": ["script sleep", "screenshots", "heap snapshots", "high-frequency logs", "database digest summary", "per-object assertions", "extra perf probes"],
            "note": "boardEnterMs is click->interactive surface visible; boardDataReadyToPaintMs starts at first board data availability; imageReadyMs only meaningful when images exist."}
