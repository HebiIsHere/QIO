"""Agent E independent expected-set calculator for Phase 3B visual acceptance.

Pure Python; does NOT import production TS culling/modules. Expected geometry comes from
raw board JSON + independently computed world viewport. ALL constants are the frozen contract.
Run:  py -3.12 phase3b_e_expected.py --board board.json --view 0,0,1 --size 1600x900 --out expected.json
"""
from __future__ import annotations
import argparse, json, math, sys
from collections import OrderedDict

ENTER = 160.0
EXIT = 260.0
FULL_ENTER = 0.55
FULL_EXIT = 0.45

def safe_scale(s):
    try: v=float(s)
    except (TypeError, ValueError): return 1.0
    return v if math.isfinite(v) and v > 0 else 1.0

def world_view(view, w, h):
    """view.x/y = CSS pixel offset of world origin inside viewport (translate then scale)."""
    s = safe_scale(view.get("scale"))
    return {"x": -float(view.get("x",0))/s, "y": -float(view.get("y",0))/s, "w": float(w)/s, "h": float(h)/s}

def _finite_rect(r):
    vals = [r.get(k) for k in ("x","y","w","h")]
    try: f=[float(v) for v in vals]
    except (TypeError, ValueError): return None
    if not all(math.isfinite(v) for v in f): return None
    if f[2] <= 0 or f[3] <= 0: return None
    return {"x":f[0], "y":f[1], "w":f[2], "h":f[3]}

def _positive_intersect(a, b):
    if not a or not b: return False
    return (a["x"] < b["x"]+b["w"] and a["x"]+a["w"] > b["x"] and a["y"] < b["y"]+b["h"] and a["y"]+a["h"] > b["y"])

def expected_view_set(items, view, width, height, kind="card", retained=None):
    """Independent visible + hysteresis buffered sets for one frame.
    items: [{id,x,y,w,h,pinned?}] raw. retained: previous buffered id set (same board only).
    Visible = strict positive-area intersection with viewport (touching edges excluded).
    Buffered = visible OR new positive-area intersection with enter buffer (160px/screen)
    OR previously retained with positive-area intersection with exit buffer (260px/screen)
    OR pinned. Invalid rects never visible; pinned ids stay buffered for protection.
    Returns dict id->flags: visible, buffered, pinned, valid, rect.
    """
    vw = world_view(view, width, height)
    s = safe_scale(view.get("scale"))
    ent, ext = ENTER / s, EXIT / s
    enter = {"x": vw["x"]-ent, "y": vw["y"]-ent, "w": vw["w"]+2*ent, "h": vw["h"]+2*ent}
    exitm = {"x": vw["x"]-ext, "y": vw["y"]-ext, "w": vw["w"]+2*ext, "h": vw["h"]+2*ext}
    out = OrderedDict(); retained = set(retained or ())
    for it in items:
        rect = _finite_rect(it)
        pin = bool(it.get("pinned"))
        vis = _positive_intersect(rect, vw)
        buf = pin or (rect is not None and (_positive_intersect(rect, enter) or (it["id"] in retained and _positive_intersect(rect, exitm))))
        if pin and rect is None: buf = True
        out[it["id"]] = {"visible": vis, "buffered": bool(buf), "pinned": pin, "valid": rect is not None, "rect": rect}
    def first_unique(ids):
        seen = set(); o = []
        for i in ids:
            if i not in seen: seen.add(i); o.append(i)
        return o
    return {"worldView": vw, "rows": out, "visible": first_unique([i["id"] for i in items if i["id"] in out and out[i["id"]]["visible"]]),
            "buffered": first_unique([i["id"] for i in items if out[i["id"]]["buffered"]]), "pinned": first_unique([i["id"] for i in items if out[i["id"]]["pinned"]])}

class ExpectedTracker:
    """Independent pure-Python state machine mirroring only the contract behavior (not production code)."""
    def __init__(self): self.reset()
    def reset(self):
        self.board = None; self.tier = {}; self.retained = set()
    def update(self, board_id, cards, view, width, height, pinned_cards=None, pinned_groups=None, groups=None, visible_link_ids=None):
        if board_id != self.board:
            self.board = board_id; self.tier = {}; self.retained = set()
        # Production tracker keeps hysteresis memory only for ids still present in the frame.
        present = {c.get("id") for c in cards if isinstance(c, dict) and isinstance(c.get("id"), str) and c.get("id")}
        self.tier = {cid: mode for cid, mode in self.tier.items() if cid in present}
        pinned_cards = set(pinned_cards or []); pinned_groups = set(pinned_groups or [])
        s = safe_scale(view.get("scale"))
        # retained = previous frame buffered ids of the SAME board (includes pins); a previously buffered card
        # stays buffered while still intersecting the wider exit buffer. Fresh (never retained) cards only enter via enter buffer.
        all_items = [dict(c, pinned=(c["id"] in pinned_cards)) for c in cards]
        # Apply pinned pseudo rect when invalid: contract pin keeps id to protect (no visible). We treat as buffered.
        culling = expected_view_set(all_items, view, width, height, retained=self.retained)
        rows = culling["rows"]
        buffered = set(culling["buffered"])
        # full/lite per card: pinned always full. Unknown -> scale>=.45 full; previous full keeps until <.45; previous lite needs >=.55
        full=set(); lite=set()
        for it in cards:
            cid=it["id"]; prev=self.tier.get(cid)
            if cid not in buffered and cid not in pinned_cards:
                # outside buffer card not mounted, lite/full exclude. Keep tier memory.
                continue
            if cid in pinned_cards: full.add(cid); continue
            if prev == "full": is_full = s >= FULL_EXIT
            elif prev == "lite": is_full = s >= FULL_ENTER
            else: is_full = s >= FULL_EXIT
            if is_full: full.add(cid)
            else: lite.add(cid)
        # tier memory for cards in buffered (including pinned? Pinned always full and should not be remembered as lite; if pinned seen full)
        for cid in buffered:
            if cid in pinned_cards: self.tier[cid] = "full"
            elif cid in full: self.tier[cid] = "full"
            elif cid in lite: self.tier[cid] = "lite"
        self.retained = set(buffered)
        # groups: visible only positive intersect; buffered (for Lead use cullGroupsByViewport) separately
        groups = groups or []
        grefresh = expected_view_set([dict(g, pinned=(g["id"] in pinned_groups)) for g in groups], view, width, height, "group")
        return {"visibleCardIds": culling["visible"], "bufferedCardIds": sorted(buffered, key=lambda x: [i["id"] for i in cards].index(x)),
                "fullCardIds": [c["id"] for c in cards if c["id"] in full], "lightweightCardIds": [c["id"] for c in cards if c["id"] in lite],
                "pinnedCardIds": [c["id"] for c in cards if c["id"] in pinned_cards], "visibleGroupIds": grefresh["visible"],
                "visibleLinkIds": list(visible_link_ids or []), "bufferedGroupIds": grefresh["buffered"], "visibleCardSet": culling}

def verify_viewall_result(raw_cards, view_before, view_after, viewport, *, min_visible=1):
    """Pure verification for clicking View All: view/scale actually changed and legal raw objects"""
    """entered the measured viewport. Uses positive-area semantics and real DOM viewport size."""
    reasons = []
    rx, ry, rs = [float(v) for v in view_before]
    ax, ay, as_ = [float(v) for v in view_after]
    changed = abs(ax - rx) > 0.01 or abs(ay - ry) > 0.01 or abs(as_ - rs) > 0.001
    if not changed: reasons.append("view-not-changed")
    ww = float(viewport[0]); wh = float(viewport[1])
    res = expected_view_set(raw_cards, {"x": ax, "y": ay, "scale": as_}, ww, wh)
    visible = res["visible"]
    if len(visible) < int(min_visible): reasons.append("no-legal-objects-in-view")
    return {"ok": bool(changed and len(visible) >= int(min_visible)), "changed": bool(changed), "viewBefore": [rx, ry, rs], "viewAfter": [ax, ay, as_],
            "visibleAfterViewAll": visible, "visibleCountAfterViewAll": len(visible), "worldView": res["worldView"], "reasons": reasons}

def card_client_point(card, view, viewport_rect, dpr=1.0):
    """Unified test coordinate formula for raw/lite cards (DOM or Canvas)."""
    """clientX = viewportRect.left + view.x + (card.x + card.w*0.5)*view.scale; Y analogous."""
    """Playwright mouse APIs take CSS pixels; DPR is returned separately for backing-store audits."""
    try:
        cx, cy, cw, ch = (float(card[k]) for k in ("x", "y", "w", "h"))
        vx, vy, s = float(view["x"]), float(view["y"]), float(view["scale"])
        left = float(viewport_rect.get("left", viewport_rect.get("x", 0))); top = float(viewport_rect.get("top", viewport_rect.get("y", 0)))
        w = float(viewport_rect.get("width", viewport_rect.get("w", 0))); h = float(viewport_rect.get("height", viewport_rect.get("h", 0)))
        if not all(math.isfinite(v) for v in (cx, cy, cw, ch, vx, vy, s, left, top, w, h)) or cw <= 0 or ch <= 0 or s <= 0: return {"valid": False, "reasons": ["bad-geometry"]}
        px = left + vx + (cx + cw * 0.5) * s; py = top + vy + (cy + ch * 0.5) * s
        inside = left < px < left + w and top < py < top + h
        return {"valid": inside, "clientX": px, "clientY": py, "cssPx": {"x": px, "y": py}, "devicePx": {"x": px * float(dpr), "y": py * float(dpr)}, "dpr": float(dpr),
                "formula": "viewportRect.left + view.x + (card.x + card.w*0.5) * view.scale", "cardId": card.get("id"), "viewportRect": {"left": left, "top": top, "width": w, "height": h}, "reasons": [] if inside else ["outside-viewport"]}
    except Exception as ex: return {"valid": False, "reasons": ["bad-input:" + str(ex)[:120]]}
if __name__ == "__main__":
    ap=argparse.ArgumentParser(); ap.add_argument("--board", required=True); ap.add_argument("--view", default="0,0,1"); ap.add_argument("--size", default="1600x900"); ap.add_argument("--out")
    a=ap.parse_args(); state=json.load(open(a.board, encoding="utf-8"))
    if "state" in state and isinstance(state["state"], dict) and "cards" in state["state"]: state=state["state"]
    x,y,s=[float(v) for v in a.view.split(",")]; width,height=[float(v) for v in a.size.split("x")]
    tr=ExpectedTracker(); plan=tr.update(state.get("boardId","b"), state.get("cards",[]), {"x":x,"y":y,"scale":s}, width, height)
    text=json.dumps(plan, ensure_ascii=False, indent=2)
    if a.out: open(a.out,"w",encoding="utf8").write(text)
    else: print(text)