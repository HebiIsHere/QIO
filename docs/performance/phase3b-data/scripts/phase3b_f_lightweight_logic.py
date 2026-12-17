# -*- coding: utf-8 -*-
"""Pure logic for phase3b_f_lightweight: unified targets, timing split, schedules, verdicts.

No Playwright / backend / production imports. Reuses phase3b_f_contract/measure/core only.
"""
from __future__ import annotations
import math
import re

import phase3b_f_contract as K
import phase3b_f_core as CORE
import phase3b_f_measure as M

FOLDED_ROW_PX = 60.0
DEFAULT_FRACTIONS = ((0.5, 0.5), (0.35, 0.42))
MAX_RELOCATIONS = 1
WHEEL_ZOOM_STEP = 120.0
WHEEL_ZOOM_SENSITIVITY = 0.0015
FORMAL_DRAG_PATH = [(2.0, 4.0)] * 10       # total (+20, +40) client CSS px; safe from f00016
SHORT_DRAG_PATH = [(0.8 * i, 0.0) for i in range(1, 11)]  # cumulative offsets, final (+8, 0) client CSS px
FORMAL_PREFER_DRAG_IDS = ("f00016", "f00017", "f00018", "f00019", "f00014", "f00015")
SHORT_REQUIRED_CATEGORIES = (
    "pan", "zoomOut", "liteDrag", "restoreZoom", "normalDrag",
    "viewAll", "restoreNormal", "enterConversation", "reenterBoard",
)


def _f(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def expected_formal_delta(client_dx, client_dy, scale):
    """Formal board delta for a real pointer delta: client CSS px / view scale. Never multiply DPR."""
    s = _f(scale)
    dx, dy = _f(client_dx), _f(client_dy)
    if s is None or s <= 0 or dx is None or dy is None:
        return None
    return (dx / s, dy / s)


def folded_display_height(card):
    """Actual painted/hit height for a folded card (same 60 px row as BoardCanvas hitRectOf)."""
    h = _f(card.get("h"))
    if h is None or h <= 0:
        return None
    return min(FOLDED_ROW_PX, h) if card.get("folded") else h


def collapsed_group_containing(card_id, groups):
    for g in groups or []:
        if not isinstance(g, dict):
            continue
        members = g.get("members") or g.get("cardIds") or []
        if bool(g.get("collapsed")) and card_id in [str(x) for x in members]:
            return str(g.get("id") or "group")
    return None


def point_in_blocker_rects(x, y, blocker_rects):
    hits = []
    for item in blocker_rects or []:
        if not isinstance(item, dict):
            continue
        try:
            l = float(item["left"]); t = float(item["top"])
            r = l + float(item.get("width", item.get("w", 0))); b = t + float(item.get("height", item.get("h", 0)))
        except (KeyError, TypeError, ValueError):
            continue
        if l <= x <= r and t <= y <= b:
            hits.append(str(item.get("label") or item.get("kind") or "blocker"))
    return hits


def _in_safe_area(x, y, vp, safe_area=None):
    try:
        l = float(vp["left"]); t = float(vp["top"]); w = float(vp.get("width", vp.get("w", 0))); h = float(vp.get("height", vp.get("h", 0)))
    except (KeyError, TypeError, ValueError):
        return False
    sa = safe_area or {"left": l + 8.0, "top": t + 8.0, "right": l + w - 8.0, "bottom": t + h - 8.0}
    return x >= sa["left"] and x <= sa["right"] and y >= sa["top"] and y <= sa["bottom"]


def _hit_class(hit):
    if not isinstance(hit, dict):
        return "none", None
    kind = str(hit.get("kind") or "")
    cid = hit.get("cardId")
    if kind == "card" or (cid and kind in ("", "card")):
        return "card", str(cid) if cid is not None else None
    if kind in ("canvas", "surface", "viewport", "none", "control", "blocker"):
        return kind, str(cid) if cid is not None else None
    return kind or "none", None


def resolve_unified_target(card, *, view, viewport_rect, dom_rects=None, groups=(), hit_tester,
                           prefer_mode=None, blocker_rects=None, dpr=1.0, safe_area=None,
                           fractions=DEFAULT_FRACTIONS, max_relocations=MAX_RELOCATIONS):
    """Resolve one real pointer target for a raw card. DOM first (real client rect); lite via
    contract formula in CSS px (no DPR multiplication). At most one relocation attempt after
    the primary point. No browser calls except the injected hit_tester (read-only elementFromPoint)."""
    cid = str(card.get("id") if isinstance(card, dict) else "")
    out = {"cardId": cid, "valid": False, "mode": None, "reasons": [], "attempts": [],
           "relocationAttempts": 0, "maxRelocations": int(max_relocations), "clientX": None, "clientY": None,
           "cssPx": None, "devicePx": None, "devicePixelRatio": float(dpr or 1.0), "hit": None,
           "source": None, "chosenFraction": None, "cardRectClient": None}
    if not cid or not isinstance(card, dict):
        out["reasons"] = ["missing-card-id"]; return out
    if bool(card.get("deleted")) or bool(card.get("hidden")):
        out["reasons"] = ["card-not-visible:" + ("deleted" if card.get("deleted") else "hidden")]; return out
    cg = collapsed_group_containing(cid, groups)
    if cg is not None:
        out["reasons"] = ["collapsed-group-member:" + cg]; return out
    wh = folded_display_height(card)
    if wh is None or _f(card.get("x")) is None or _f(card.get("y")) is None or _f(card.get("w")) is None or wh <= 0:
        out["reasons"] = ["bad-card-geometry"]; return out
    vp = viewport_rect or {}
    try:
        vw = float(vp.get("width", vp.get("w", 0))); vh = float(vp.get("height", vp.get("h", 0)))
        if vw <= 0 or vh <= 0:
            out["reasons"] = ["missing-viewport"]; return out
    except Exception:
        out["reasons"] = ["bad-viewport"]; return out
    dom = dom_rects or {}
    in_dom = cid in dom
    mode = "dom" if in_dom else "lite"
    if prefer_mode == "lite" and in_dom:
        out["reasons"] = ["mode-dom-not-lite"]; out["mode"] = "dom"; return out
    if prefer_mode == "dom" and not in_dom:
        out["reasons"] = ["mode-lite-not-dom"]; out["mode"] = "lite"; return out
    attempts_n = 1 + max(0, min(1, int(max_relocations)))
    fr_list = list(fractions)[:attempts_n] or [(0.5, 0.5)]
    for i, frac in enumerate(fr_list):
        fx, fy = float(frac[0]), float(frac[1])
        attempt = {"index": i, "relocation": i > 0, "fraction": [fx, fy], "mode": mode,
                   "clientX": None, "clientY": None, "valid": False, "reasons": [], "hit": None}
        if mode == "dom":
            r = dom[cid]
            try:
                rx, ry, rw, rh = float(r["x"]), float(r["y"]), float(r["w"]), float(r["h"])
            except (KeyError, TypeError, ValueError):
                attempt["reasons"] = ["bad-dom-rect"]; out["attempts"].append(attempt); continue
            if rw <= 0 or rh <= 0:
                attempt["reasons"] = ["zero-dom-rect"]; out["attempts"].append(attempt); continue
            px = rx + rw * fx; py = ry + rh * fy
            attempt["cardRectClient"] = {"left": rx, "top": ry, "width": rw, "height": rh}
            reasons = []
            if not _in_safe_area(px, py, vp, safe_area):
                reasons.append("outside-safe-area")
            reasons += ["blocked-by:" + b for b in point_in_blocker_rects(px, py, blocker_rects)]
            try:
                hit = hit_tester(px, py)
            except Exception as ex:
                hit = {"kind": "error", "error": str(ex)[:120]}
            hk, hcid = _hit_class(hit)
            attempt["hit"] = hit
            if hk == "card" and hcid == cid:
                pass
            elif hk == "card":
                reasons.append("hit-other-card:" + str(hcid))
            elif hk in ("control", "blocker"):
                reasons.append("blocked-by:" + str(hit.get("im") or hit.get("label") or hk))
            else:
                reasons.append("dom-card-not-hit:" + hk)
            attempt["clientX"] = px; attempt["clientY"] = py
            attempt["hitClass"] = hk
            attempt["reasons"] = reasons
            attempt["valid"] = not reasons
            attempt["source"] = "dom-real-client-rect"
            out["attempts"].append(attempt)
            if attempt["valid"]:
                out.update({"valid": True, "mode": "dom", "clientX": px, "clientY": py, "hit": hit,
                            "source": "dom-real-client-rect", "chosenFraction": [fx, fy],
                            "cardRectClient": attempt.get("cardRectClient")})
                break
        else:
            eff_card = dict(card); eff_card["h"] = wh
            pt = K.lite_card_client_point(eff_card, view or {"x": 0, "y": 0, "scale": 1}, vp, dpr=dpr,
                                          safe_area=safe_area, exclude_rects=blocker_rects or [], fraction=(fx, fy))
            attempt["source"] = "contract-lite-formula-css-px"
            if not pt.get("valid"):
                attempt["reasons"] = list(pt.get("reasons") or ["lite-formula-invalid"])
                attempt["contract"] = {"clientX": pt.get("clientX"), "clientY": pt.get("clientY"), "reasons": pt.get("reasons")}
                out["attempts"].append(attempt)
                continue
            px, py = float(pt["clientX"]), float(pt["clientY"])
            attempt["clientX"] = px; attempt["clientY"] = py
            attempt["cardRectClient"] = pt.get("cardRectClient")
            reasons = []
            try:
                hit = hit_tester(px, py)
            except Exception as ex:
                hit = {"kind": "error", "error": str(ex)[:120]}
            hk, hcid = _hit_class(hit)
            attempt["hit"] = hit
            if hk == "card" and hcid == cid:
                pass
            elif hk == "card":
                reasons.append("hit-other-card:" + str(hcid))
            elif hk in ("surface", "viewport", "canvas"):
                pass
            elif hk in ("control", "blocker"):
                reasons.append("blocked-by:" + str(hit.get("im") or hit.get("label") or hk))
            else:
                reasons.append("lite-point-not-on-canvas:" + hk)
            attempt["hitClass"] = hk
            attempt["reasons"] = reasons
            attempt["valid"] = not reasons
            if attempt["valid"]:
                resolved_mode = "dom" if (hk == "card" and hcid == cid) else "lite"
                out.update({"valid": True, "mode": resolved_mode, "clientX": px, "clientY": py, "hit": hit,
                            "source": "contract-lite-formula-css-px", "chosenFraction": [fx, fy],
                            "cardRectClient": pt.get("cardRectClient"), "contract": {"insideSafeArea": pt.get("insideSafeArea"), "formula": pt.get("formula")}})
                break
            out["attempts"].append(attempt)
    if out["valid"]:
        out["relocationAttempts"] = max(0, len(out["attempts"]) - 1)
        out["cssPx"] = {"x": out["clientX"], "y": out["clientY"]}
        out["devicePx"] = {"x": out["clientX"] * float(dpr or 1.0), "y": out["clientY"] * float(dpr or 1.0)}
        out["reasons"] = []
    else:
        out["relocationAttempts"] = max(0, len(out["attempts"]) - 1)
        last = out["attempts"][-1] if out["attempts"] else {}
        out["reasons"] = list(last.get("reasons") or ["no-attempt"])
        out["mode"] = mode
        out["hit"] = last.get("hit")
    return out


def select_interaction_target(cards, *, view, viewport_rect, dom_rects, groups=(), hit_tester,
                              prefer_mode=None, blocker_rects=None, dpr=1.0, safe_area=None,
                              learn_dom=False):
    """Try a finite ordered candidate list once each; return first valid target plus rejected reasons.
    Per-target relocation is capped by resolve_unified_target (max 1)."""
    rejected = []
    dom = dict(dom_rects or {})
    for card in cards or []:
        res = resolve_unified_target(card, view=view, viewport_rect=viewport_rect, dom_rects=dom,
                                     groups=groups, hit_tester=hit_tester, prefer_mode=prefer_mode,
                                     blocker_rects=blocker_rects, dpr=dpr, safe_area=safe_area)
        if res.get("valid"):
            res["rejectedBefore"] = rejected
            return res
        rejected.append({"cardId": str(card.get("id")), "mode": res.get("mode"), "reasons": list(res.get("reasons") or []),
                         "relocationAttempts": res.get("relocationAttempts")})
        if learn_dom and res.get("mode") == "dom":
            dom.pop(str(card.get("id")), None)
    return {"valid": False, "cardId": None, "reasons": ["no-valid-candidate"], "rejected": rejected,
            "relocationAttempts": 0, "attempts": []}


def _dest_rect(card, formal_dx, formal_dy):
    try:
        x = float(card["x"]) + float(formal_dx); y = float(card["y"]) + float(formal_dy)
        w = float(card["w"]); h = folded_display_height(card) if card.get("folded") else float(card["h"])
        return {"x": x, "y": y, "w": w, "h": h}
    except (KeyError, TypeError, ValueError):
        return None


def _rects_overlap(a, b):
    return (a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
            and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"])


def is_plain_drag_landing_safe(card, client_dx, client_dy, scale, cards, groups=()):
    """True when a plain (non-group) drag destination neither overlaps another card nor lands in a group
    (so dropCard will not freeDropSpot-nudge or join/leave a group)."""
    delta = expected_formal_delta(client_dx, client_dy, scale)
    if delta is None:
        return False, ["bad-delta-or-scale"]
    dest = _dest_rect(card, delta[0], delta[1])
    if dest is None:
        return False, ["bad-card-geometry"]
    reasons = []
    if dest["x"] < 0 or dest["y"] < 0:
        reasons.append("destination-negative")
    cid = str(card.get("id"))
    if collapsed_group_containing(cid, groups) is not None or any(isinstance(g, dict) and cid in [str(x) for x in (g.get("members") or g.get("cardIds") or [])] for g in groups or []):
        reasons.append("target-card-in-group")
    for other in cards or []:
        if not isinstance(other, dict) or str(other.get("id")) == cid or other.get("deleted") or other.get("hidden"):
            continue
        orect = {"x": float(other.get("x", 0)), "y": float(other.get("y", 0)),
                 "w": float(other.get("w", 0)), "h": float(other.get("h", 0))}
        if _rects_overlap(dest, orect):
            reasons.append("destination-overlaps:" + str(other.get("id")))
            break
    px = dest["x"] + dest["w"] * 0.5; py = dest["y"] + dest["h"] * 0.5
    for g in groups or []:
        if not isinstance(g, dict) or g.get("deleted"):
            continue
        try:
            gx, gy, gw, gh = float(g.get("x", 0)), float(g.get("y", 0)), float(g.get("w", 0)), float(g.get("h", 0))
        except (TypeError, ValueError):
            continue
        if gw > 0 and gh > 0 and gx <= px <= gx + gw and gy <= py <= gy + gh:
            reasons.append("destination-in-group:" + str(g.get("id")))
            break
    return (not reasons), reasons


def choose_drag_candidates(cards, groups, visible_ids, *, client_deltas, scale, prefer_ids=(), exclude_kinds=("file",)):
    """Ordered plain cards whose drag destination is overlap/group-safe for the given path.
    client_deltas = (dx, dy) or list of alternatives; first safe delta is recorded."""
    visible = set(str(x) for x in (visible_ids or []))
    pairs = client_deltas if isinstance(client_deltas, list) and client_deltas and isinstance(client_deltas[0], (list, tuple)) else [client_deltas]
    prefer = [str(x) for x in prefer_ids]
    out = []
    for c in cards or []:
        if not isinstance(c, dict): continue
        cid = str(c.get("id"))
        if c.get("deleted") or c.get("hidden") or cid not in visible: continue
        if c.get("folded"): continue
        if str(c.get("kind") or "text") in exclude_kinds: continue
        if any(bool(g.get("collapsed")) or cid in [str(x) for x in (g.get("members") or g.get("cardIds") or [])] for g in groups or [] if isinstance(g, dict)):
            continue
        chosen = None
        for delta in pairs:
            ok, _ = is_plain_drag_landing_safe(c, delta[0], delta[1], scale, cards, groups)
            if ok:
                chosen = (float(delta[0]), float(delta[1])); break
        if chosen is None: continue
        out.append({"card": c, "clientDelta": chosen,
                    "expectedDelta": expected_formal_delta(chosen[0], chosen[1], scale)})
    out.sort(key=lambda item: (prefer.index(str(item["card"].get("id"))) if str(item["card"].get("id")) in prefer else len(prefer), str(item["card"].get("id"))))
    return out


def derive_action_timings(kind, split, *, wheel_times=None, driver_wall_ms=None):
    """Split real input vs trajectory vs applied change without script pre-input waits.

    dragCardMs/panMs/zoomMs: real input start -> last observed rAF change frame (drag/pan use
    wrapper stableAtMs, which is >= pointerup and >= last change+1 frame; zoom has no pointerup so
    uses last observed change frame directly, never the wrapper's idle-wait-inflated stableAtMs).
    firstResponseMs = first real input -> first change frame. applyLatencyMs = last real input ->
    applied end. inputTrajectoryMs = in-page pointerdown..pointerup or first..last wheel event.
    """
    kind = str(kind or "")
    sp = split if isinstance(split, dict) else {}
    probe = sp.get("probe") if isinstance(sp.get("probe"), dict) else {}
    out = {"kind": kind, "primaryKey": {"dragCard": "dragCardMs", "pan": "panMs", "zoom": "zoomMs"}.get(kind),
           "primaryMs": None, "dragCardMs": None, "panMs": None, "zoomMs": None,
           "firstResponseMs": None, "inputTrajectoryMs": None, "applyLatencyMs": None,
           "firstTargetMoveMs": None, "maxFrameGapMs": sp.get("maxFrameGapMs"),
           "framesTotal": sp.get("framesTotal"), "stableObservedMs": None,
           "scriptDriverWallMs": _f(driver_wall_ms), "reasons": []}
    reasons = out["reasons"]
    changes = [float(x) for x in (probe.get("changeFrames") or []) if _f(x) is not None]
    moves = [float(x) for x in (probe.get("targetMoveFrames") or []) if _f(x) is not None]
    last_change = _f(probe.get("lastChangeFrameMs"))
    if last_change is None and changes:
        last_change = max(changes)
    if last_change is None and moves:
        last_change = max(moves)
    stable = _f(sp.get("stableAtMs"))
    if kind in ("dragCard", "pan"):
        down = _f(probe.get("pointerDownAtMs")); up = _f(probe.get("pointerUpAtMs"))
        if down is None: reasons.append("missing-real-pointerdown")
        if up is None: reasons.append("missing-real-pointerup")
        if down is not None and up is not None:
            if up < down: reasons.append("pointerup-before-pointerdown")
            else:
                out["inputTrajectoryMs"] = round(up - down, 3)
                out["scriptInputTrajectoryMs"] = _f(sp.get("inputTrajectoryMs"))
                if stable is not None and stable >= up:
                    out["stableObservedMs"] = round(stable - down, 3)
                    if not reasons:
                        primary = round(stable - down, 3)
                        out["primaryMs"] = primary
                        out["dragCardMs" if kind == "dragCard" else "panMs"] = primary
                        out["applyLatencyMs"] = round(stable - up, 3)
                else:
                    reasons.append("missing-or-invalid-stable")
                if down is not None:
                    if changes:
                        val = round(changes[0] - down, 3)
                        if val >= 0: out["firstResponseMs"] = val
                        else: reasons.append("first-change-before-pointerdown")
                    else:
                        reasons.append("no-view-change-frame")
                if down is not None and moves and kind == "dragCard":
                    val = round(min(moves) - down, 3)
                    if val >= 0: out["firstTargetMoveMs"] = val
                if down is not None and last_change is not None and last_change < down:
                    reasons.append("last-change-before-pointerdown")
        if not reasons and out["primaryMs"] is None: reasons.append("missing-primary")
    elif kind == "zoom":
        wt = [float(x) for x in (wheel_times or []) if _f(x) is not None]
        if not wt:
            reasons.append("missing-real-wheel-event-timestamps")
        else:
            first_w, last_w = min(wt), max(wt)
            out["wheelEventCount"] = len(wt)
            if last_w < first_w: reasons.append("bad-wheel-order")
            out["inputTrajectoryMs"] = round(last_w - first_w, 3)
            if last_change is not None and last_change >= last_w:
                out["primaryMs"] = round(last_change - first_w, 3)
                out["zoomMs"] = out["primaryMs"]
                out["applyLatencyMs"] = round(last_change - last_w, 3)
                if changes:
                    val = round(changes[0] - first_w, 3)
                    if val >= 0: out["firstResponseMs"] = val
                    else: reasons.append("first-change-before-first-wheel")
                else:
                    reasons.append("no-view-change-frame")
            else:
                reasons.append("last-change-before-last-wheel-or-missing")
        if stable is not None and wt:
            out["stableObservedMs"] = round(stable - min(wt), 3)
            out["stableObservedNote"] = ("zoom wrapper wait-loop was still running at stop; stableObservedMs includes "
                                         "driver wait frames and is NOT the primary zoomMs" if stable > (last_change or 0) + 40 else "observed stable")
        if not reasons and out["primaryMs"] is None: reasons.append("missing-primary")
        out["scriptDriverWallMs"] = _f(driver_wall_ms)
    else:
        reasons.append("unsupported-kind")
    return out


def default_formal_schedule(scenarios=("L1", "L2", "L3")):
    """B warm, T warm, then B1,T1,T2,B2,B3,T3 per scenario (24 groups total, one version at a time)."""
    entries = []
    order = [("B", True, 0), ("T", True, 0), ("B", False, 1), ("T", False, 1), ("T", False, 2), ("B", False, 2), ("B", False, 3), ("T", False, 3)]
    for sc in scenarios:
        for ver, warm, rnd in order:
            entries.append({"scenario": sc, "version": ver, "warmup": bool(warm), "round": int(rnd), "orderIndex": len(entries)})
    return entries


def zoom_steps_for_target(scale_from, target_scale=1.0, zoom_delta=-WHEEL_ZOOM_STEP, max_steps=40):
    """Number of real wheel events (each factor exp(-deltaY*0.0015)) to move scale_from toward target."""
    s0, s1, d = _f(scale_from), _f(target_scale), _f(zoom_delta)
    if s0 is None or s1 is None or d is None or s0 <= 0 or s1 <= 0 or d == 0:
        return None
    ratio = s1 / s0
    factor = math.exp(-d * WHEEL_ZOOM_SENSITIVITY)
    if factor <= 0 or factor == 1.0:
        return None
    n = int(round(math.log(ratio) / math.log(factor)))
    return max(1, min(int(max_steps), n))


class ShortCheckWindow:
    """Real monotonic deadline window; no operation-count goal."""
    def __init__(self, duration_s, now_fn, started_at=None):
        self.duration_s = float(duration_s)
        self.now_fn = now_fn
        self.start = float(now_fn() if started_at is None else started_at)

    def elapsed(self):
        return max(0.0, float(self.now_fn()) - self.start)

    def remaining(self):
        return max(0.0, self.duration_s - self.elapsed())

    def expired(self):
        return self.elapsed() >= self.duration_s

    def should_start(self, min_remaining_s=0.0):
        return (not self.expired()) and self.remaining() > float(min_remaining_s)


def run_timed_loop(window, *, step_fn, sleep_fn, gap_s=0.4, min_gap_s=0.3, max_gap_s=0.8, max_steps=100000):
    """Time-budget loop used by short check. Stops when monotonic deadline expires (or after a huge
    safety max_steps only to avoid a broken frozen clock). Inter-operation gap clamped 300-800ms."""
    steps = 0; results = []
    gap = max(float(min_gap_s), min(float(max_gap_s), float(gap_s)))
    while (not window.expired()) and steps < int(max_steps):
        res = step_fn(steps)
        steps += 1
        results.append(res)
        if window.expired():
            break
        ms = int(round(min(gap, window.remaining()) * 1000.0))
        if ms > 0:
            sleep_fn(ms)
    return {"stepsCompleted": steps, "results": results, "elapsedSec": round(window.elapsed(), 3),
            "deadlineReached": bool(window.expired()), "exitReason": "deadline" if window.expired() else "safety-max-steps",
            "durationRequestedSec": window.duration_s}


def op_success(op):
    """Only a verified successful, non-invalid operation counts as success."""
    return isinstance(op, dict) and op.get("success") is True and not bool(op.get("invalid"))


def _op_failure_reason(op):
    if not isinstance(op, dict):
        return "bad-operation-record"
    r = op.get("failureReason") or op.get("error")
    if r:
        return str(r)[:400]
    if op.get("success") is True and op.get("invalid"):
        return "marked-invalid-despite-success-flag"
    if op.get("success") is not True:
        return "operation-reported-failure"
    return None


def summarize_short_check(*, duration_requested_s, elapsed_s, exit_reason, operations, page_errors=None,
                          resource_samples=None, fatal_error=None, deadline_reached=None, cleanup_ops=None):
    """Build structured short-check summary; short-term verdict is separate from long-term durability."""
    ops = [o for o in (operations or []) if isinstance(o, dict)]
    cleanup = [o for o in (cleanup_ops or []) if isinstance(o, dict)]
    all_ops = ops + cleanup
    by_kind = {}
    failed_ops = []
    for op in ops:
        k = str(op.get("kind") or "unknown")
        b = by_kind.setdefault(k, {"total": 0, "success": 0, "failed": 0, "afterDeadlineSuccess": 0})
        b["total"] += 1
        if op_success(op):
            b["success"] += 1
        else:
            b["failed"] += 1
            failed_ops.append({"kind": k, "failureReason": _op_failure_reason(op), "cardId": op.get("targetCardId"), "mode": op.get("targetMode")})
    for op in cleanup:
        k = str(op.get("kind") or "cleanup")
        b = by_kind.setdefault(k, {"total": 0, "success": 0, "failed": 0, "afterDeadlineSuccess": 0})
        b["total"] += 1
        if op_success(op):
            b["success"] += 1; b["afterDeadlineSuccess"] += 1
        else:
            b["failed"] += 1; failed_ops.append({"kind": k, "afterDeadline": True, "failureReason": _op_failure_reason(op)})
    required = {}
    for cat in SHORT_REQUIRED_CATEGORIES:
        b = by_kind.get(cat, {"total": 0, "success": 0, "failed": 0, "afterDeadlineSuccess": 0})
        on_budget_success = b["success"] - b["afterDeadlineSuccess"]
        required[cat] = {"success": on_budget_success, "total": b["total"], "ok": on_budget_success >= 1}
    all_required_ok = all(v["ok"] for v in required.values())
    errors = []
    if fatal_error:
        errors.append("fatal:" + str(fatal_error)[:400])
    pe = list(page_errors or [])
    pe_norm = [e if isinstance(e, str) else str(e) for e in pe]
    if pe_norm:
        errors.append("page-errors:" + str(len(pe_norm)))
    if failed_ops:
        errors.append("failed-operations:" + str(len(failed_ops)))
    if not all_required_ok:
        errors.append("required-categories-missing:" + ",".join(k for k, v in required.items() if not v["ok"]))
    if int(duration_requested_s) > 300:
        errors.append("short-check-duration-cap-exceeded")
    if deadline_reached is None:
        deadline_reached = (exit_reason == "deadline")
    if not deadline_reached:
        errors.append("deadline-not-reached:" + str(exit_reason))
    res_samples = [r for r in (resource_samples or []) if isinstance(r, dict)]
    res_ok = all(r.get("ok") is not False for r in res_samples)
    labels = [str(r.get("label")) for r in res_samples]
    got_h0 = "H0" in labels; got_e = "E" in labels
    mid_count = sum(1 for lab in labels if lab.startswith("M") or lab.startswith("S"))
    if not res_ok:
        errors.append("resource-sample-failed")
    if not got_h0 or not got_e or mid_count < 2:
        errors.append("resource-samples-incomplete:H0=%s,E=%s,mid=%d" % (got_h0, got_e, mid_count))
    end_sample = next((r for r in reversed(res_samples) if str(r.get("label")) == "E"), None)
    end_view = (end_sample or {}).get("view") or {}
    end_scale = _f(end_view.get("scale"))
    end_state_ok = bool(end_sample and end_sample.get("boardVisible") and end_scale is not None and 0.75 <= end_scale <= 1.25)
    if not end_state_ok:
        errors.append("end-state-not-normal-board-view")
    lite_drags = [o for o in all_ops if o.get("kind") == "liteDrag"]
    lite_drag_success = sum(1 for o in lite_drags if op_success(o))
    total_success = sum(1 for o in all_ops if op_success(o))
    total_failed = len(all_ops) - total_success
    short_passed = bool((not errors) and all_required_ok and not failed_ops and not pe_norm and res_ok and end_state_ok)
    h0, e = (res_samples[0] if res_samples else {}), (end_sample or {})
    summary = {
        "kind": "short-term-memory-interaction-check",
        "durationRequestedSec": float(duration_requested_s), "elapsedSec": round(float(elapsed_s), 3),
        "exitReason": exit_reason, "deadlineReached": bool(deadline_reached),
        "totalOps": len(all_ops), "onBudgetOps": len(ops), "cleanupOps": len(cleanup),
        "successfulOps": total_success, "failedOps": total_failed,
        "byKind": by_kind, "requiredCategories": required, "allRequiredCategoriesSucceeded": all_required_ok,
        "liteDrag": {"total": len(lite_drags), "success": lite_drag_success, "failed": len(lite_drags) - lite_drag_success},
        "failedOperations": failed_ops[:50], "pageErrors": pe_norm,
        "resourceSamples": [{"label": r.get("label"), "elapsedSec": r.get("elapsedSec"), "forcedGc": r.get("forcedGc"),
                             "ok": r.get("ok"), "view": r.get("view"), "boardVisible": r.get("boardVisible"),
                             "heapUsedBytes": r.get("heapUsedBytes"), "domNodes": r.get("domNodes"),
                             "liveDomNodes": r.get("liveDomNodes"), "eventListeners": r.get("eventListeners"),
                             "fullMounted": r.get("fullMounted"), "litePainted": r.get("litePainted"),
                             "expectedVisible": r.get("expectedVisible"), "missingCount": r.get("missingCount"),
                             "duplicateCount": r.get("duplicateCount")} for r in res_samples],
        "resourceDeltaH0ToE": {
            "heapUsedBytes": ((_f(e.get("heapUsedBytes")) - _f(h0.get("heapUsedBytes"))) if _f(e.get("heapUsedBytes")) is not None and _f(h0.get("heapUsedBytes")) is not None else None),
            "domNodes": ((_f(e.get("domNodes")) - _f(h0.get("domNodes"))) if _f(e.get("domNodes")) is not None and _f(h0.get("domNodes")) is not None else None),
            "eventListeners": ((_f(e.get("eventListeners")) - _f(h0.get("eventListeners"))) if _f(e.get("eventListeners")) is not None and _f(h0.get("eventListeners")) is not None else None),
            "note": "single short-check observation; no leak threshold and no long-term trend claim"},
        "failureReasons": errors,
        "conclusion": {
            "shortTermCheck": {"result": "PASS" if short_passed else "FAIL", "passed": short_passed,
                               "scope": "约%d秒短时交互/内存检查：单浏览器上下文、单页面、隔离真实后端、500卡混合板（headless Edge，不是 Windows Tauri Release）" % int(duration_requested_s)},
            "longTermDurability": {"result": "NOT VERIFIED", "verified": False,
                                   "reason": "本轮主动取消60分钟/30000次操作耐久与长期内存稳定性检查；短时通过不得表述为长期稳定或60分钟耐久通过。"},
        },
    }
    return summary


def _vals_from_samples(rows, getter):
    vals = []
    for r in rows:
        try:
            v = getter(r)
        except Exception:
            v = None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            vals.append(float(v))
    return vals


def summarize_formal_raw(raw):
    """Descriptive medians for valid (non-warmup) formal samples only. Invalid/warmup rows are
    counted and listed, never promoted to valid and never removed from raw."""
    raw = raw if isinstance(raw, dict) else {}
    meta = raw.get("meta") or {}
    samples = [s for s in (raw.get("samples") or []) if isinstance(s, dict)]
    scenarios_req = list(meta.get("scenarios") or ["L1", "L2", "L3"])
    formal_metrics = ("boardFirstPaintMs", "boardStableMs", "dragCardMs", "panMs", "zoomMs")
    component_metrics = {
        "dragCard": ("firstResponseMs", "firstTargetMoveMs", "inputTrajectoryMs", "applyLatencyMs", "maxFrameGapMs", "stableObservedMs"),
        "pan": ("firstResponseMs", "inputTrajectoryMs", "applyLatencyMs", "maxFrameGapMs", "stableObservedMs"),
        "zoom": ("firstResponseMs", "inputTrajectoryMs", "applyLatencyMs", "maxFrameGapMs", "stableObservedMs", "wheelEventCount"),
    }
    def timing_of(s, key):
        return ((s.get("timings") or {}).get(key) or {}) if isinstance(s.get("timings"), dict) else {}
    def mount_of(s):
        return s.get("mountMetrics") if isinstance(s.get("mountMetrics"), dict) else {}
    out = {"kind": "lightweight-formal-summary", "generatedAt": raw.get("generatedAt") or meta.get("generatedAt"),
           "meta": {k: meta.get(k) for k in ("startedAt", "finishedAt", "elapsedSec", "viewport", "dpr", "backendSrc", "backendPy", "probePy", "isTauriRelease", "schedule", "datasets", "attachments", "health", "probeKind")},
           "buildIdentity": meta.get("buildIdentity") or {}, "scenarios": {},
           "errors": raw.get("errors") or [], "fatal": meta.get("fatal")}
    all_ok = True
    for sc in scenarios_req:
        rows = [s for s in samples if s.get("scenario") == sc]
        sc_out = {"versions": {}}
        for ver in ("B", "T"):
            vrows = [s for s in rows if s.get("version") == ver]
            warm = [s for s in vrows if s.get("warmup")]
            formal = [s for s in vrows if not s.get("warmup")]
            valid_formal = [s for s in formal if s.get("valid") is True]
            invalid_formal = [s for s in formal if s.get("valid") is not True]
            if not (len(warm) == 1 and len(formal) == 3 and len(valid_formal) == 3):
                all_ok = False
            med = {k: CORE.summarize_values(_vals_from_samples(valid_formal, (lambda s, k=k: mount_of(s).get(k)) if k in ("boardFirstPaintMs", "boardStableMs") else (lambda s, k=k: timing_of(s, {"dragCardMs": "dragCard", "panMs": "pan", "zoomMs": "zoom"}[k]).get(k)))) for k in formal_metrics}
            comp = {}
            for act, keys in component_metrics.items():
                comp[act] = {k: CORE.summarize_values(_vals_from_samples(valid_formal, lambda s, act=act, k=k: timing_of(s, act).get(k))) for k in keys}
            hmem = CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: ((s.get("resources") or {}).get("heap") or {}).get("usedSize")))
            domn = CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: ((s.get("resources") or {}).get("domCounters") or {}).get("nodes")))
            live = CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: ((s.get("resources") or {}).get("snapshot") or {}).get("nodes")))
            lsn = CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: ((s.get("resources") or {}).get("domCounters") or {}).get("jsEventListeners")))
            acc_vals = lambda s, k: ((s.get("resources") or {}).get("accounting") or {}).get(k)
            sc_out["versions"][ver] = {
                "warmupSamples": len(warm), "formalSamples": len(formal), "validFormal": len(valid_formal),
                "invalidFormal": len(invalid_formal), "validWarmup": sum(1 for s in warm if s.get("valid") is True),
                "medians": med, "components": comp,
                "resources": {"heapUsedBytes": hmem, "domCounterNodes": domn, "liveDomNodes": live, "jsEventListeners": lsn,
                              "fullMounted": CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: acc_vals(s, "fullMounted"))),
                              "litePainted": CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: acc_vals(s, "lightweightPainted"))),
                              "expectedVisible": CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: acc_vals(s, "expectedVisible"))),
                              "missingCount": CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: len(acc_vals(s, "missing") or []))),
                              "duplicateCount": CORE.summarize_values(_vals_from_samples(valid_formal, lambda s: acc_vals(s, "duplicateCount")))},
                "validSampleOrders": [s.get("orderIndex") for s in valid_formal],
                "invalidSamples": [{"order": s.get("orderIndex"), "round": s.get("round"), "reasons": s.get("invalidReasons") or [], "error": s.get("error")} for s in invalid_formal],
                "imageLoad": [{"order": s.get("orderIndex"), "valid": s.get("valid"), "allReady": ((s.get("images") or {}).get("allExpectedVisibleImagesReady")), "ready": ((s.get("images") or {}).get("readyVisibleImageCards")), "expected": ((s.get("images") or {}).get("expectedVisibleImageCards"))} for s in valid_formal],
                "pageErrors": sum(len(s.get("pageErrors") or []) for s in valid_formal),
            }
        out["scenarios"][sc] = sc_out
    comparison = {}
    for sc in scenarios_req:
        b = out["scenarios"].get(sc, {}).get("versions", {}).get("B", {}).get("medians") or {}
        t = out["scenarios"].get(sc, {}).get("versions", {}).get("T", {}).get("medians") or {}
        comparison[sc] = {}
        for k in formal_metrics:
            bv, tv = (b.get(k) or {}).get("median"), (t.get(k) or {}).get("median")
            comparison[sc][k] = {"baselineMedian": bv, "targetMedian": tv,
                                 "ratioTtoB": (round(tv / bv, 6) if bv not in (None, 0) and tv is not None else None),
                                 "nPerVersion": 3}
    out["comparison"] = comparison
    out["comparisonNote"] = "每场景每版本仅 3 个有效正式样本；中位数与比值仅为描述性，不构成统计显著性/回归门禁结论，不恢复 >=10 样本或扩展到 20 样本的旧规则。"
    errors = list(out.get("errors") or [])
    complete = bool(all_ok and not errors and not out.get("fatal") and all(sc in out["scenarios"] for sc in scenarios_req))
    out["formalDataComplete"] = complete
    out["dataStatus"] = "COMPLETE_VALID_3_PER_VERSION" if complete else "INCOMPLETE_OR_FAILED"
    out["warmupAllValid"] = all((out["scenarios"].get(sc, {}).get("versions", {}).get(ver, {}).get("validWarmup") == 1) for sc in scenarios_req for ver in ("B", "T"))
    out["conclusion"] = {
        "formalData": {"complete": complete, "status": out["dataStatus"],
                       "note": "仅当三场景×B/T 各 1 预热 + 3 有效正式样本全部有效且无错误时为 COMPLETE；否则如实 INCOMPLETE_OR_FAILED。"},
        "performanceRegression": {"result": "NOT EVALUATED", "note": "3 样本/版本仅报中位数与描述性比值；未做也不声称回归/显著性 PASS。"},
        "longTermDurability": {"result": "NOT VERIFIED"},
        "releaseScope": {"note": "headless Edge 浏览器 + 隔离真实后端；不是 Windows Tauri Release/WebView2（由 P5 另测）。"},
    }
    return out
