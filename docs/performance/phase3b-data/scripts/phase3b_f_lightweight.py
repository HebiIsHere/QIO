# -*- coding: utf-8 -*-
"""Phase 3B final lightweight official browser entry (B/T formal L1-L3, bounded short memory check).

This runner directly calls the verified R6 measurement helpers in phase3b_f_measure / contract / core / runtime.
It never routes through old closeout_page or phase3b_f_formal.measure_action. Old formal/alternate/endurance
scripts are retained only for historical reproduction and must NOT be used as this round's official entry.
"""
from __future__ import annotations
import argparse, datetime, hashlib, json, math, os, shutil, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase3b_f_runtime as R
import phase3b_f_browser as B
import phase3b_f_contract as K
import phase3b_f_measure as M
import phase3b_f_core as CORE
import phase3b_f_fixtures as FX
import phase3b_f_closeout_fixtures as FF
import phase3b_f_attachments as Attach
import phase3b_f_formal as F
import phase3b_f_lightweight_logic as L
from playwright.sync_api import sync_playwright

VIEWPORT = (1656, 1026)
VIEW = {"x": 0.0, "y": 0.0, "scale": 1.0}
FORMAL_PATH = [(12.0, 0.0)] * 10   # total (+120, 0) CSS px; the same trajectory for B and T.
SHORT_DRAG_PATH = [(0.8 * i, 0.0) for i in range(1, 11)]  # cumulative offsets, final (+8,0) CSS px
SHORT_DORMAL_PATH = [(1.6 * i, 0.0) for i in range(1, 11)]  # cumulative offsets, final (+16,0) CSS px
WHEEL_STEP = 120.0
SCENARIOS = ("L1", "L2", "L3")
T_PRODUCTION_SHA = "89f66129c08367a5ff62e3e0a226d54547c47ce5"
B_SHA = "940f95fd2779a7eab06fac6c712c61b68ed4c18a"
S_SHA = "e5232607e777f680ad1487c18638bc306f64dc8a"


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def discover_topic_board(be, dist, static_url, pw):
    """Boot one isolated real browser page using the exact exclusive backend port, then read the actual topic board id."""
    probe = B.ServedProduction(pw, dist, static_url, be.token, viewport=VIEWPORT, dpr=1, headless=True, view=None, board_id="board_default", backend_port=be.port)
    try:
        B.wait_board(probe.page, 30000, allow_empty=True)
        bid = B.wait_until(lambda: F.topic_state_id(probe), timeout=15000)
        if not bid:
            paths = []
            try: paths = [r.get("path", "") for r in json.loads(probe.js()).get("requests", []) if str(r.get("path", "")).endswith("/state")][:12]
            except Exception: pass
            raise RuntimeError("no topic board state request observed; state paths=%r" % (paths,))
        return bid
    finally:
        probe.close()


def snapshot_state(be, bid):
    return be.req("/api/interactive/boards/%s/state" % bid).get("state") or {}


def state_fingerprint(state):
    return FX.semantic_digest(state)["semanticSha256"]


def card_by_id(state, cid):
    return next((c for c in state.get("cards", []) if c.get("id") == cid), None)


def pos_of(card):
    if not isinstance(card, dict):
        return None
    return {k: card.get(k) for k in ("x", "y", "w", "h")}


def _diff_values(a, b, path=""):
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            av, bv = a.get(k), b.get(k)
            if av != bv:
                if isinstance(av, dict) and isinstance(bv, dict):
                    out += _diff_values(av, bv, path + "." + str(k))
                else:
                    out.append({"path": path + "." + str(k), "before": av, "after": bv})
    elif a != b:
        out.append({"path": path, "before": a, "after": b})
    return out


def state_diff(before, after):
    """Post-timing field-level diff (does not serialize huge states inside timing)."""
    bc = {c["id"]: c for c in before.get("cards", []) if isinstance(c, dict)}
    ac = {c["id"]: c for c in after.get("cards", []) if isinstance(c, dict)}
    changes = []
    for cid in sorted(set(bc) | set(ac)):
        if cid not in bc or cid not in ac:
            changes.append({"cardId": cid, "added": cid not in bc, "removed": cid not in ac}); continue
        fields = []
        for key in sorted(set(bc[cid]) | set(ac[cid])):
            if bc[cid].get(key) != ac[cid].get(key):
                fields += _diff_values(bc[cid].get(key), ac[cid].get(key), key)
        if fields: changes.append({"cardId": cid, "fields": fields})
    groups_b = {str(g.get("id")): g for g in before.get("groups", []) if isinstance(g, dict)}
    groups_a = {str(g.get("id")): g for g in after.get("groups", []) if isinstance(g, dict)}
    group_changes = []
    for gid in sorted(set(groups_b) | set(groups_a)):
        if gid not in groups_b or gid not in groups_a:
            group_changes.append({"groupId": gid, "added": gid not in groups_b, "removed": gid not in groups_a}); continue
        diffs = _diff_values(groups_b[gid], groups_a[gid])
        if diffs: group_changes.append({"groupId": gid, "fields": diffs})
    links_b = {str(l.get("id")): l for l in before.get("links", []) if isinstance(l, dict)}
    links_a = {str(l.get("id")): l for l in after.get("links", []) if isinstance(l, dict)}
    link_changes = []
    for lid in sorted(set(links_b) | set(links_a)):
        if lid not in links_b or lid not in links_a:
            link_changes.append({"linkId": lid, "added": lid not in links_b, "removed": lid not in links_a}); continue
        diffs = _diff_values(links_b[lid], links_a[lid])
        if diffs: link_changes.append({"linkId": lid, "fields": diffs})
    return {"cardChanges": changes, "groupChanges": group_changes, "linkChanges": link_changes,
            "selectionChanged": before.get("selection") != after.get("selection"), "changed": bool(changes or group_changes or link_changes or before.get("selection") != after.get("selection"))}


def explain_image_ratio_settlement(diff):
    """Return (benign, reasons). Production may converge an image card's displayed w/h and write meta.display once
    after its thumbnail is first decoded. This is display metadata, never a pan-driven move or meaning/content edit.
    Strictly allow only card meta.display + geometry on image-kind file cards; any content/group/link/selection change rejects."""
    reasons = []
    changes = diff.get("cardChanges") or []
    if diff.get("groupChanges"): reasons.append("group-fields-changed")
    if diff.get("linkChanges"): reasons.append("link-fields-changed")
    if diff.get("selectionChanged"): reasons.append("selection-changed")
    if not changes: reasons.append("no-card-changes")
    for ch in changes:
        if ch.get("added") or ch.get("removed"): reasons.append("card-set-changed:" + str(ch.get("cardId"))); continue
        fields = ch.get("fields") or []
        image_ratio_only = bool(fields)
        for f in fields:
            path = str(f.get("path") or "")
            if path in ("updatedAt",): continue
            if path in ("x", "y", "w", "h"): continue
            if path == "meta" or path.startswith("meta."):
                # only the display fact subtree (meta.display) plus possibly its version bookkeeping; meta.name/file must match.
                leaf = path.split(".", 2)[2] if path.startswith("meta.") else path
                if leaf.startswith("display"): continue
                if leaf in ("version",): continue # attachments don't change here, but only if display changed too checked below.
                image_ratio_only = False; reasons.append("non-display-meta-field:" + path); continue
            if path in ("version",): continue  # authoritative CAS version can advance on a saved ratio receipt
            image_ratio_only = False; reasons.append("non-image-ratio-field:" + path)
        if not any(str(f.get("path", "")).startswith("meta.display") for f in fields):
            image_ratio_only = False; reasons.append("geometry-or-version-changed-without-meta.display:" + str(ch.get("cardId")))
        # Eligibility by image filename extension (production identifies image attachments by file, not kind='image').
        names = []
        for side in ("before", "after"):
            pass
        if image_ratio_only:
            # recover image extension from meta.name/value payload around diff is impractical; caller passes original state check separately.
            pass
    return (not reasons), reasons


def wait_state_quiescent(be, bid, *, timeout=3.0, stable_reads=3, interval_ms=160):
    """Outside timing: wait until backend state digest is unchanged for consecutive reads. Image ratio display settlement
    is legitimate on first visible decode; this ensures both B/T begin every timed action from a quiescent board."""
    start = time.monotonic(); prev = None; same = 0; last_state = None
    while time.monotonic() - start < timeout:
        st = snapshot_state(be, bid)
        sig = state_fingerprint(st)
        if sig == prev: same += 1
        else: same = 0; prev = sig
        last_state = st
        if same >= stable_reads - 1:
            return {"quiescent": True, "waitedMs": round((time.monotonic() - start) * 1000.0, 1), "digest": sig}
        time.sleep(interval_ms / 1000.0)
    return {"quiescent": False, "waitedMs": round((time.monotonic() - start) * 1000.0, 1), "digest": prev}


def element_hit(page, x, y):
    return page.evaluate("""(p) => {
      const e = document.elementFromPoint(p.x, p.y);
      if (!e) return {kind:'none'};
      const card = e.closest && e.closest('[data-im="card"][data-card-id]');
      if (card) return {kind:'card', cardId:card.getAttribute('data-card-id'), tag:card.tagName};
      if (e.closest && (e.closest('[data-im="card-toolbar"]') || e.closest('button') || e.closest('input') || e.closest('textarea') || e.closest('[role="dialog"]') || e.closest('[data-im="group"]'))) return {kind:'control', im:(e.getAttribute && (e.getAttribute('data-im') || e.className)) || e.tagName};
      const cls = typeof e.className === 'string' ? e.className : (e.getAttribute && e.getAttribute('class')) || '';
      if (e.classList && (e.classList.contains('board-viewport') || e.classList.contains('board-surface') || e.classList.contains('board-lite-layer'))) return {kind:'viewport', cls};
      if (e.tagName === 'CANVAS' && e.getAttribute('data-im') === 'board-lite-canvas') return {kind:'canvas'};
      return {kind:'other', tag:e.tagName, im:e.getAttribute && e.getAttribute('data-im'), cls:String(cls).slice(0,100)};
    }""", {"x": float(x), "y": float(y)})


def resolve_card_target(page, card, view, viewport, dom_rects, *, target_mode=None, dpr=1.0):
    """Unified DOM-first / lite-formula target resolver (CSS px, no DPR multiplication).

    For a lite candidate, use contract.lite_card_client_point with the measured viewport and actual view.
    A DOM target uses its real DOM rect. One re-location attempt (alternate fraction) max. Never accepts an
    occluding other card / control as the target. Returns explicit reasons when invalid.
    """
    out = {"valid": False, "cardId": card.get("id"), "mode": None, "reasons": [], "attempts": [], "relocationAttempts": 0}
    cid = str(card.get("id") or "")
    if card.get("deleted") or card.get("hidden"):
        out["reasons"] = ["card-not-visible"]; return out
    in_dom = cid in dom_rects and card.get("id") in dom_rects
    mode = "dom" if in_dom else "lite"
    if target_mode:
        mode = "dom" if (in_dom and target_mode == "dom") else "lite"
        if target_mode == "dom" and not in_dom:
            out["reasons"] = ["dom-card-not-mounted"]; return out
    out["mode"] = mode
    attempts = [(0.5, 0.5, False), (0.35, 0.42, True)]
    for fx, fy, relocate in attempts:
        att = {"relocation": relocate, "fraction": [fx, fy], "mode": mode, "clientX": None, "clientY": None, "reasons": [], "hit": None}
        if mode == "dom":
            r = dom_rects.get(card.get("id"))
            if not r or r.get("w", 0) <= 0 or r.get("h", 0) <= 0:
                att["reasons"] = ["missing-dom-rect"]; out["attempts"].append(att); continue
            x = float(r["x"]) + float(r["w"]) * fx; y = float(r["y"]) + float(r["h"]) * fy
        else:
            # folded rows have 60px effective hit height; keep the actual visual geometry for low-zoom hit.
            eff = dict(card); eff["h"] = L.folded_display_height(card) or card.get("h")
            pt = K.lite_card_client_point(eff, view, viewport, dpr=dpr, fraction=(fx, fy))
            if not pt.get("valid"):
                att["reasons"] = list(pt.get("reasons") or ["invalid-formula"]); out["attempts"].append(att); continue
            x, y = float(pt["clientX"]), float(pt["clientY"])
        att["clientX"], att["clientY"] = x, y
        reasons = []
        if not (viewport["left"] + 4 <= x <= viewport["left"] + viewport["width"] - 4 and viewport["top"] + 4 <= y <= viewport["top"] + viewport["height"] - 4):
            reasons.append("outside-safe-viewport")
        hit = element_hit(page, x, y); att["hit"] = hit
        hk = hit.get("kind")
        if mode == "dom":
            if hk != "card" or hit.get("cardId") != cid: reasons.append("dom-target-not-hit:" + str(hk) + ":" + str(hit.get("cardId") or hit.get("im") or hit.get("tag")))
        else:
            # Before pointerdown a lite card is Canvas-painted; the DOM event target is the viewport/surface/canvas (or a transient full card promoted earlier).
            if hk == "card" and hit.get("cardId") == cid:
                mode = "dom"; out["mode"] = "dom"
            elif hk in ("card", "control"): reasons.append("lite-target-blocked-by:" + str(hit.get("cardId") or hit.get("im") or hk))
            elif hk not in ("viewport", "canvas"): reasons.append("lite-target-not-on-surface:" + str(hk) + ":" + str(hit.get("tag") or hit.get("im")))
        att["reasons"] = reasons; att["valid"] = not reasons
        out["attempts"].append(att)
        if att["valid"]:
            out.update({"valid": True, "mode": mode, "clientX": x, "clientY": y, "chosenFraction": [fx, fy], "hit": hit,
                        "source": "dom-bounding-rect" if mode == "dom" else "contract-lite-formula-css-px"})
            if not relocate: out["relocationAttempts"] = 0
            else: out["relocationAttempts"] = 1
            return out
    out["reasons"] = list(out["attempts"][-1]["reasons"]) if out["attempts"] else ["no-attempt"]
    out["relocationAttempts"] = 1 if len(out["attempts"]) > 1 else 0
    return out


def choose_plain_card(state, view, visible_ids, client_dx, client_dy, dom_rects=None, *, prefer_ids=(), allow_kinds=("text", "reply")):
    """Pick a plain, ungrouped, visible text/reply card whose destination is collision/group-free (production drop rules).
    Returns ordered candidate info, independent of any UI internal counter."""
    scale = float(view["scale"]); out = []
    group_member = set()
    for g in state.get("groups", []):
        if g.get("deleted"): continue
        for m in g.get("members", []):
            group_member.add(str(m))
    visset = set(visible_ids)
    prefer = [str(x) for x in prefer_ids]
    for c in state.get("cards", []):
        cid = str(c.get("id"))
        if cid not in visset or c.get("deleted") or c.get("hidden") or c.get("folded"): continue
        if str(c.get("kind") or "text") not in allow_kinds: continue
        if cid in group_member: continue
        dx, dy = float(client_dx) / scale, float(client_dy) / scale
        dest = {"x": float(c["x"]) + dx, "y": float(c["y"]) + dy, "w": float(c["w"]), "h": float(c["h"])}
        if dest["x"] < 0 or dest["y"] < 0: continue
        if any(L._rects_overlap(dest, {"x": float(o["x"]), "y": float(o["y"]), "w": float(o["w"]), "h": float(o["h"])}) for o in state.get("cards", []) if o.get("id") != cid and not o.get("deleted") and not o.get("hidden")): continue
        px, py = dest["x"] + dest["w"] * 0.5, dest["y"] + dest["h"] * 0.5
        if any((not g.get("deleted")) and g.get("members") and float(g.get("x",0)) <= px <= float(g.get("x",0)) + float(g.get("w",0)) and float(g.get("y",0)) <= py <= float(g.get("y",0)) + float(g.get("h",0)) for g in state.get("groups", [])): continue
        # Optional conservative group frame overlap check (not required by drop resolution but keeps away from header).
        if any((not g.get("deleted")) and L._rects_overlap(dest, {"x": float(g.get("x",0)), "y": float(g.get("y",0)), "w": float(g.get("w",0)), "h": float(g.get("h",0))}) for g in state.get("groups", [])): continue
        out.append({"id": cid, "card": c, "expectedDelta": (dx, dy), "clientDelta": (float(client_dx), float(client_dy))})
    out.sort(key=lambda x: (prefer.index(x["id"]) if x["id"] in prefer else len(prefer), x["id"]))
    return out


def choose_visible_plain(state, view, viewport, dom_rects, client_dx, client_dy, *, prefer_ids=()):
    wv = CORE.world_view(viewport["width"], viewport["height"], "matrix(%s,0,0,%s,%s,%s)" % (view["scale"], view["scale"], view["x"], view["y"]))
    vis = CORE.expected_visible_ids(state.get("cards", []), wv)
    cands = choose_plain_card(state, view, vis, client_dx, client_dy, dom_rects, prefer_ids=prefer_ids)
    return vis, cands


def image_ui_status(page):
    try:
        return page.evaluate("""() => {
          const images = [...document.images].map(i => ({src:i.currentSrc || i.src, alt:i.alt||'', complete:i.complete, naturalWidth:i.naturalWidth, naturalHeight:i.naturalHeight, im:i.getAttribute('data-im')||'', inCard:!!(i.closest && i.closest('[data-im="card"]'))}));
          const articles = [...document.querySelectorAll('[data-im="card"][data-card-id]')].map(a => {
            const imgs = [...a.querySelectorAll('img')].filter(i => i.getAttribute('data-im') !== 'card-icon').map(i=>({im:i.getAttribute('data-im')||'', complete:i.complete, naturalWidth:i.naturalWidth, naturalHeight:i.naturalHeight, src:(i.currentSrc||i.src||'').slice(0,140)}));
            const canv = [...a.querySelectorAll('canvas')].map(c => ({im:c.getAttribute('data-im')||'', w:c.width, h:c.height}));
            const previews = [...a.querySelectorAll('[data-preview-state]')].map(p=>({state:p.getAttribute('data-preview-state'), im:p.getAttribute('data-im')||p.tagName}));
            return {id:a.getAttribute('data-card-id'), imgs, canv, previews};
          });
          return {docImages:images, cards:articles};
        }""")
    except Exception as ex:
        return {"error": str(ex)[:250]}


def collect_resources(bp, be, bid, raw_cards, *, force_gc=True, label=None):
    """Post-timing only: forced GC optional, JS heap, CDP DOM counters, node count, independent Canvas pixel sampling, accounting."""
    page = bp.page
    gc_errors = []
    if force_gc:
        try: bp.cdp.send("HeapProfiler.collectGarbage")
        except Exception as ex: gc_errors.append(str(ex)[:120])
    snap = bp.snapshot()
    if not snap.get("ok"):
        return {"ok": False, "error": "snapshot unavailable", "snapshot": snap}
    wv = CORE.world_view(snap["viewport"]["w"], snap["viewport"]["h"], snap["transform"])
    full_ids = [x["id"] for x in snap.get("fullCards", [])]
    lite_ids = []
    lite_evidence = None
    if snap.get("lite"):
        try:
            tr = CORE.parse_transform(snap["transform"])
            lite_evidence = bp.canvas_card_sample(raw_cards, tr, snap["viewport"])
            lite_ids = list(lite_evidence.get("paintedIds") or [])
        except Exception as ex:
            lite_evidence = {"error": str(ex)[:200], "paintedIds": []}
    acc = CORE.evaluate_render_accounting(raw_cards, wv, full_ids, lite_ids, [])
    try: heap = bp.heap()
    except Exception as ex: heap = {"error": str(ex)[:160]}
    try: dom = bp.dom()
    except Exception as ex: dom = {"error": str(ex)[:160]}
    try: metrics = bp.metrics()
    except Exception as ex: metrics = {"error": str(ex)[:160]}
    res = {"ok": True, "label": label, "forcedGc": bool(force_gc), "gcErrors": gc_errors, "snapshot": snap, "worldView": wv,
           "accounting": acc, "liteEvidence": lite_evidence, "liteIdsFromPixelSampling": lite_ids,
           "heap": heap, "domCounters": dom, "metrics": metrics, "pageErrors": list(getattr(bp, "page_errors", []))[:20],
           "consoleErrors": list(getattr(bp, "console", []))[-10:], "images": image_ui_status(page)}
    return res


def flatten_resources(res):
    if not isinstance(res, dict) or not res.get("ok"): return {}
    snap = res.get("snapshot") or {}; acc = res.get("accounting") or {}; dom = res.get("domCounters") or {}; heap = res.get("heap") or {}; metrics = res.get("metrics") or {}
    return {"heapUsedBytes": heap.get("usedSize"), "heapTotalBytes": heap.get("totalSize"),
            "domNodes": dom.get("nodes"), "liveDomNodes": snap.get("nodes"), "documents": dom.get("documents"),
            "eventListeners": dom.get("jsEventListeners"), "cdpNodes": metrics.get("Nodes"), "cdpListeners": metrics.get("JSEventListeners"),
            "fullMounted": acc.get("fullMounted"), "litePainted": acc.get("lightweightPainted"), "litePixelSampled": len(res.get("liteIdsFromPixelSampling") or []),
            "expectedVisible": acc.get("expectedVisible"), "actualVisible": acc.get("actualVisible"), "buffered": acc.get("buffered"),
            "missingCount": len(acc.get("missing") or []), "duplicateCount": acc.get("duplicateCount"), "coverageComplete": acc.get("coverageComplete")}


def make_identity(version, dist, harness=None, dataset="", runtime="0.3.8"):
    source = B_SHA if version == "B" else T_PRODUCTION_SHA
    fe = ""
    if version == "T":
        try: fe = CORE.tree_manifest(Path(__file__).resolve().parents[4] / "frontend" / "src")["sha256"]
        except Exception: fe = ""
    ident = CORE.build_identity(sourceCommit=source, frontendTree=fe, dist=dist, harness=harness or str(Path(__file__).resolve()), dataset=dataset, runtimeVersion=runtime, generatedAt=now_iso())
    ident["label"] = version
    ident["distPath"] = str(Path(dist).resolve())
    ident["identityNote"] = "B baseline commit; T production code 89f66129; this round has no production-source changes (T and S tree same). S integration HEAD e5232607."
    return ident


def dataset_for(scenario, atts):
    if scenario == "L1": return FX.make_fixedvisible(100)
    if scenario == "L3": return FX.make_fixedvisible(1000)
    if scenario == "L2":
        if not atts or not atts.get("images") or not atts.get("files"): raise RuntimeError("L2 mixed requires uploaded synthetic image+file attachments")
        ds = FF.make_mixed_closeout(500, atts)
        ds["name"] = "L2-mixed-500"
        return ds
    raise ValueError(scenario)


def dataset_summary(ds, atts=None):
    cards = ds.get("cards", [])
    kinds = L or {}
    hist = {}
    for c in cards:
        k = str(c.get("kind") or "text") + (":folded" if c.get("folded") else "")
        hist[k] = hist.get(k, 0) + 1
    content_lengths = [len(str(c.get("content") or "")) for c in cards]
    return {"name": ds.get("name"), "cardCount": len(cards), "groupCount": len(ds.get("groups", [])), "linkCount": len(ds.get("links", [])),
            "kindHistogram": hist, "foldedCount": sum(1 for c in cards if c.get("folded")), "imageCardCount": sum(1 for c in cards if str((c.get("meta") or {}).get("name") or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp"))),
            "contentLengths": {"total": sum(content_lengths), "max": max(content_lengths) if content_lengths else 0, "min": min(content_lengths) if content_lengths else 0},
            "layout": {"visible": [dict(pos_of(c), id=c.get("id")) for c in cards if float(c.get("y", 0)) < 1400][:20] if ds.get("name","").startswith("f-fixedvisible") or ds.get("name","").startswith("L2-") else "see fixture", "initialView": ds.get("initialView")},
            "attachments": atts, "semanticDigest": FX.semantic_digest({"cards": cards, "groups": ds.get("groups", []), "links": ds.get("links", []), "selection": [], "participationVersion": 1})}


def formal_schedule(scenarios=SCENARIOS):
    return L.default_formal_schedule(tuple(scenarios))


def wait_board_stable(bp, timeout=15.0):
    time.sleep(0.0)
    deadline = time.monotonic() + timeout
    last = None; stable = 0
    while time.monotonic() < deadline:
        info = bp.page.evaluate("""() => { const c=document.querySelector('canvas[data-im="board-lite-canvas"]'); return {cards:document.querySelectorAll('[data-im="card"][data-card-id]').length, lite:c?Number(c.dataset.liCardCount||0):0, surface:!!document.querySelector('.board-surface')}; }""")
        key = (info.get("cards"), info.get("lite"), info.get("surface"))
        if key != last: last = key; stable = 0
        stable += 1
        if info.get("surface") and stable >= 3 and (info.get("cards", 0) + info.get("lite", 0) > 0 or timeout < 3): return info
        bp.page.wait_for_timeout(80)
    return last or {}


def measure_zoom_with_wheel_times(bp, zoom_steps, zoom_delta, raw_cards, state_reader, view_reader, page_errors_reader, start_point=None):
    bp.page.evaluate("""() => { window.__finalWheelTimes=[]; if (window.__finalWheelCap) document.removeEventListener('wheel', window.__finalWheelCap, true); window.__finalWheelCap=(e)=>{ window.__finalWheelTimes.push(performance.now()); }; document.addEventListener('wheel', window.__finalWheelCap, true); }""")
    try:
        res = M.measure_view_action(bp, "zoom", start_point=start_point, raw_cards=raw_cards, state_reader=state_reader, view_reader=view_reader, page_errors_reader=page_errors_reader, zoom_steps=int(zoom_steps), zoom_delta=float(zoom_delta))
        wheel_times = bp.page.evaluate("() => (window.__finalWheelTimes || []).slice()")
    finally:
        try: bp.page.evaluate("() => { if (window.__finalWheelCap) document.removeEventListener('wheel', window.__finalWheelCap, true); }")
        except Exception: pass
    timing = L.derive_action_timings("zoom", (res or {}).get("split") or {}, wheel_times=wheel_times, driver_wall_ms=(res or {}).get("driverWallMs"))
    timing["wheelTimesObserved"] = len(wheel_times)
    return res, timing


def wait_reload_board(bp, timeout=25.0):
    B.wait_board(bp.page, timeout=int(timeout*1000))
    bp.page.wait_for_function("()=>!!document.querySelector('.board-surface')", timeout=int(timeout*1000))
    M.wait_frames(bp, 2)


def ell_image_ready_summary(res):
    if not isinstance(res, dict): return None
    imgs = [i for i in res.get("images", {}).get("docImages", []) if i.get("inCard") and i.get("naturalWidth", 0) > 0]
    ready = sum(1 for i in imgs if i.get("complete"))
    return {"documentImagesInCardsReady": ready, "documentImagesInCardsLoaded": len(imgs), "allReady": bool(ready > 0 and ready == len(imgs))}


def wait_visible_image_ratio_settled(bp, be, bid, ds, *, timeout=2000):
    """Outside timing: image cards write meta.display + proportional h on first visible decode. Wait until no
    pending image-cover decode and state digest is stable over a quiet window. Returns an explicit observation;
    never considers per-request tokens or serializes the whole state inside any timing interval."""
    start = time.monotonic(); reads = []; last = None; changed_ms = None
    while (time.monotonic() - start) * 1000 < timeout:
        st = snapshot_state(be, bid); sig = state_fingerprint(st)
        now_ms = round((time.monotonic() - start) * 1000)
        if last is not None and sig != last: changed_ms = now_ms
        last = sig
        pending = bp.page.evaluate("""() => { const covers=[...document.querySelectorAll('[data-im="card"][data-card-id] img[data-im="card-cover-img"]')]; const unready=[...document.querySelectorAll('[data-im="card-cover"][data-preview-state]')].filter(e=>e.getAttribute('data-preview-state') !== 'ready'); return {covers:covers.length, incomplete:covers.filter(i=>!i.complete||i.naturalWidth<=0).length, unready:unready.length}; }""")
        reads.append({"ms":now_ms, "incomplete":pending.get("incomplete"), "unready":pending.get("unready")})
        if pending.get("covers", 0) > 0 and pending.get("incomplete") == 0 and pending.get("unready") == 0 and len(reads) >= 4:
            # a quiet tail of 2*160ms with no state digest change after any image settlement
            if changed_ms is None or now_ms - changed_ms >= 320:
                return {"settled":True,"waitedMs":now_ms,"changedAtMs":changed_ms,"reads":reads[-3:]}
        bp.page.wait_for_timeout(110)
    # no visible image cards needing asynchronous ratio settlement: return honest flag not fake true.
    return {"settled":False,"waitedMs":round((time.monotonic()-start)*1000),"changedAtMs":changed_ms,"reads":reads[-3:]}


def image_settlement_only(diff, before=None, after=None):
    """Post-timing diff whitelist: a display-only image ratio settlement written by production on first decode.
    Allow ONLY: (a) meta.display addition with numeric width/height/aspectRatio on an image-extension file card,
    (b) proportional h change on that same card, (c) updatedAt (and optional meta.version/CAS) for that card,
    (d) server-omission of default collapsed:false on unchanged groups. Everything else is a real change.
    Returns (allowed, reasons, evidence)."""
    reasons = []; evidence = {"displayConvergence": []}
    bc = {c["id"]: c for c in (before or {}).get("cards", []) if isinstance(c, dict)}
    ac = {c["id"]: c for c in (after or {}).get("cards", []) if isinstance(c, dict)}
    for ch in diff.get("cardChanges") or []:
        cid = str(ch.get("cardId")); fields = ch.get("fields") or []
        if ch.get("added") or ch.get("removed"):
            reasons.append("card-set-changed:" + cid); continue
        bcard, acard = bc.get(cid), ac.get(cid)
        if not (isinstance(bcard, dict) and isinstance(acard, dict)):
            reasons.append("missing-card-snapshot:" + cid); continue
        name = str(acard.get("meta", {}).get("name") or acard.get("meta", {}).get("file", {}).get("name") or "")
        image_ext = name.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"))
        if not image_ext or acard.get("kind") != "file":
            reasons.append("non-image-card-diff:" + cid); continue
        paths = [str(f.get("path")) for f in fields]
        display_before = (bcard.get("meta") or {}).get("display")
        display_after = (acard.get("meta") or {}).get("display")
        geom_before = pos_of(bcard); geom_after = pos_of(acard)
        for f in fields:
            path = str(f.get("path") or ""); bv = f.get("before"); av = f.get("after")
            if path == "meta.display":
                if display_before not in (None, {}) or not isinstance(display_after, dict):
                    reasons.append("meta.display-not-initial-settlement:" + cid); continue
                if not all(isinstance(display_after.get(k), (int, float)) for k in ("width", "height")) or display_after.get("width", 0) <= 0 or display_after.get("height", 0) <= 0:
                    reasons.append("bad-meta.display-values:" + cid)
                if not isinstance(display_after.get("aspectRatio"), (int, float)) or not (0.01 <= float(display_after.get("aspectRatio")) <= 100):
                    reasons.append("bad-meta.display-aspect:" + cid)
                if geom_before["x"] != geom_after["x"] or geom_before["y"] != geom_after["y"] or geom_before["w"] != geom_after["w"]:
                    reasons.append("image-settlement-moved-card:" + cid)
                if abs(float(geom_after["h"] or 0) - float(geom_before["w"] or 0) / float(display_after["aspectRatio"])) > 2.0 and abs(float(geom_after["h"] or 0) - float(geom_after["w"] or 0) / float(display_after["aspectRatio"])) > 2.0:
                    reasons.append("image-settlement-height-not-proportional:" + cid)
            elif path in ("h", "updatedAt", "version", "meta.version"):
                continue
            else:
                reasons.append("non-image-ratio-field:" + path)
        if "meta.display" in paths and isinstance(display_after, dict):
            # residual fields besides allowed set? any extra top-level key other than allowed is already captured above (path names)
            evidence["displayConvergence"].append({"cardId":cid, "metaDisplay":display_after, "hBefore":geom_before["h"], "hAfter":geom_after["h"], "name":name})
    # groups: only normalized absence of default collapsed:false allowed.
    for gch in diff.get("groupChanges") or []:
        if gch.get("added") or gch.get("removed"):
            reasons.append("group-set-changed:" + str(gch.get("groupId"))); continue
        for f in gch.get("fields") or []:
            if str(f.get("path")) == ".collapsed" and (f.get("before") is False and f.get("after") is None):
                continue
            reasons.append("group-meaning-changed:" + str(gch.get("groupId")) + ":" + str(f.get("path")))
    if diff.get("linkChanges"):
        reasons.append("link-changed:" + str(len(diff["linkChanges"])))
    if diff.get("selectionChanged"):
        reasons.append("selection-changed")
    return (not reasons), reasons, evidence


def stable_board_after_reset(bp, be, bid, ds, *, wait_ratio=True):
    """Same B/T initial conditions: stable DOM/layout, then wait any first-visible image ratio settlement OUTSIDE timing."""
    wait_board_stable(bp, timeout=15.0)
    M.wait_frames(bp, 2)
    out = {}
    if wait_ratio:
        out["ratioSettlement"] = wait_visible_image_ratio_settled(bp, be, bid, ds)
    out["quiescence"] = wait_state_quiescent(be, bid, timeout=2.5, stable_reads=3, interval_ms=160)
    return out


def run_formal(a):
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    evidence = out / "evidence"
    if not evidence.exists(): shutil.copytree(HERE, evidence)  # immutable local copy of exact measurement modules for this run
    R.EVIDENCE = out / "run-evidence"
    (R.EVIDENCE / "runtime").mkdir(parents=True, exist_ok=True)
    (R.EVIDENCE / "fixtures").mkdir(parents=True, exist_ok=True)
    # Scripts imported modules that hold their own HERE/EVIDENCE refs; set the shared runtime one only (Attach uses same module R).
    py_runtime = sys.version.split()[0]
    meta = {"startedAt": now_iso(), "kind": "phase3b-final-lightweight-formal", "entry": "phase3b_f_lightweight.py --mode formal",
            "scenarios": list(SCENARIOS), "viewport": list(VIEWPORT), "dpr": 1, "backendSrc": str(Path(a.backend_src).resolve()),
            "backendPy": str(R.BACKEND_PY), "probePy": sys.executable, "python": py_runtime, "isTauriRelease": False,
            "schedule": formal_schedule(), "distB": str(Path(a.dist_b).resolve()), "distT": str(Path(a.dist_t).resolve()),
            "sameLayoutBasis": "B and T use exact same JSON dataset; same Edge headless binary/version; same viewport 1656x1026 CSS px; same view identity; same real mouse path; isolation backend; one active browser at a time",
            "rawLargeFiles": "local ignored output only; no DB/binaries/large screenshots committed", "builds": {},
            "measurementModules": {"contract": str(HERE / "phase3b_f_contract.py"), "measure": str(HERE / "phase3b_f_measure.py"), "core": str(HERE / "phase3b_f_core.py"), "runtime": str(HERE / "phase3b_f_runtime.py"), "browser": str(HERE / "phase3b_f_browser.py"), "logic": str(HERE / "phase3b_f_lightweight_logic.py")},
            "layoutCountsNote": "L1/L3 initial visible ~20 through fixed-visible fixture layout only; production has no 20-card cap."}
    raw = {"meta": meta, "samples": [], "errors": [], "createdAt": now_iso()}
    be = srv = pw = bp = None; static = None; static_b = None
    try:
        R.BACKEND_PY = Path(a.backend_py) if a.backend_py else R.BACKEND_PY
        # Register BOTH ephemeral static origins BEFORE constructing Backend so allowed-origins includes both.
        # B and T MUST be served from different ports/directories: never serve dist-T to baseline B.
        static = R.StaticServer(Path(a.dist_t).resolve(), port=0)
        static_b = R.StaticServer(Path(a.dist_b).resolve(), port=0)
        meta["staticPort"] = static.srv.server_port
        meta["staticPortB"] = static_b.srv.server_port
        be = R.Backend(data_dir=out / "backend-data", port=0)
        be.start(Path(a.backend_src).resolve())
        meta["backendPort"] = be.port
        srv = R.start_fake_provider(); be.seed_fake(srv.server_port)
        meta["health"] = be.req("/api/health")
        pw = sync_playwright().start()
        probe_browser = pw.chromium.launch(executable_path=R.EDGE, headless=True, args=["--no-first-run"])
        meta["browserVersion"] = probe_browser.version
        probe_browser.close()
        # discover real topic board using the target production build + real isolated backend (explicit exclusive port).
        bid = discover_topic_board(be, Path(a.dist_t).resolve(), static.url, pw)
        meta["activeBoardId"] = bid
        atts = {}
        if "L2" in a.scenarios:
            atts, upload_res = Attach.prepare(be)
            meta["attachmentUpload"] = {"createdImages": len(atts.get("images", [])), "createdFiles": len(atts.get("files", [])), "raw": upload_res}
            if not atts.get("images") or not atts.get("files"):
                raise RuntimeError("synthetic attachments upload failed: %r" % (upload_res,))
        datasets = {sc: dataset_for(sc, atts) for sc in a.scenarios}
        meta["datasets"] = {sc: dataset_summary(ds, atts) for sc, ds in datasets.items()}
        meta["attachments"] = atts
        identB = make_identity("B", Path(a.dist_b).resolve(), a.expected_dist_b)
        identT = make_identity("T", Path(a.dist_t).resolve(), a.expected_dist_t)
        if a.expected_dist_b and identB["distTreeSha256"] != a.expected_dist_b: raise RuntimeError("dist-B tree mismatch %s != %s" % (identB["distTreeSha256"], a.expected_dist_b))
        if a.expected_dist_t and identT["distTreeSha256"] != a.expected_dist_t: raise RuntimeError("dist-T tree mismatch %s != %s" % (identT["distTreeSha256"], a.expected_dist_t))
        meta["buildIdentity"] = identT
        meta["buildIdentities"] = {"B": identB, "T": identT}
        meta["datasetIdentity"] = {"datasets": {k: dataset_summary(ds, atts)["semanticDigest"] for k, ds in datasets.items()}, "attachments": atts}
        schedule = formal_schedule(a.scenarios)
        if a.smoke:
            schedule = []
            for sc in a.scenarios:
                for v in ("B", "T"):
                    schedule.append({"scenario": sc, "version": v, "warmup": True, "round": 0, "orderIndex": len(schedule)})
            outprefix = "smoke"
        else: outprefix = "raw"
        write_json(out / "raw.json", raw)

        for entry in schedule:
            sc, ver = entry["scenario"], entry["version"]
            ds = datasets[sc]; dist = Path(a.dist_t if ver == "T" else a.dist_b).resolve(); ds_view = VIEW
            sample = {"orderIndex": entry["orderIndex"], "scenario": sc, "version": ver, "warmup": bool(entry["warmup"]), "round": entry["round"],
                      "startedAt": now_iso(), "valid": False, "invalidReasons": [], "timings": {}, "actions": {}, "errors": []}
            t_sample0 = time.monotonic()
            try:
                be.reset_board(ds, bid, ds_view)  # restore scene outside every timing interval
                ver_url = static_b.url if ver == "B" else static.url
                sample["servedVersion"] = ver; sample["servedDist"] = str((Path(a.dist_b) if ver == "B" else Path(a.dist_t)).resolve()); sample["servedUrl"] = ver_url
                bp = B.ServedProduction(pw, dist, ver_url, be.token, viewport=VIEWPORT, dpr=1, headless=True, view=ds_view, board_id=bid, backend_port=be.port)
                # Assert the HTTP origin actually serves the selected version directory, not the other build.
                # Compare exact wire bytes: read_text normalizes Windows CRLF while the HTTP response keeps CRLF.
                from urllib.request import urlopen
                with urlopen(ver_url + "/index.html", timeout=10) as resp: served_index = resp.read()
                disk_index = ((Path(a.dist_b) if ver == "B" else Path(a.dist_t)).resolve() / "index.html").read_bytes()
                if served_index != disk_index: raise RuntimeError("static origin served wrong dist for version " + ver)
                bp.page.goto(ver_url + "/#/", wait_until="load", timeout=30000)
                bp.page.wait_for_function("()=>{const e=document.querySelector('[data-target-mode=\"interactive\"]'); if(!e)return false; const r=e.getBoundingClientRect(); return r.width>0&&r.height>0;}", timeout=30000)
                M.prepare_probes(bp, mount=True)
                # actual mount split timing from real click -> stable rAF frames; nothing extra inside this call.
                mm = M.measure_enter_board(bp, image_expected=(sc == "L2"), timeout_ms=30000)
                sample["mountMetrics"] = mm
                sample["initialBoardWait"] = stable_board_after_reset(bp, be, bid, ds)
                if sc == "L2":
                    # image readiness is captured post-timing (does not retroactively alter mount timing).
                    try:
                        bp.page.wait_for_function("""() => [...document.querySelectorAll('[data-im="card"][data-card-id] img')].length > 0 && [...document.querySelectorAll('[data-im="card"][data-card-id] img')].every(i=>i.complete)""", timeout=8000)
                    except Exception as ex:
                        sample["errors"].append("image-wait:" + str(ex)[:160])
                    M.wait_frames(bp, 2)
                # post-timing resource observation at stable initial board.
                res0 = collect_resources(bp, be, bid, ds["cards"], force_gc=True, label="formal-initial")
                resf = flatten_resources(res0)
                sample["resources"] = res0
                if not resf.get("coverageComplete") or resf.get("missingCount") or resf.get("duplicateCount"):
                    sample["invalidReasons"].append("initial-resource-accounting-not-clean")
                if resf.get("expectedVisible") != 20: sample["invalidReasons"].append("expected-visible-not-20:" + str(resf.get("expectedVisible")))
                # --- drag (real mouse, contract target resolver, backend formal verification)
                dom = M.dom_geometry(bp); actual_view = K.parse_surface_transform(dom["transform"])
                vp = dom["viewport"]; dom_rects = {x["id"]: x for x in dom.get("fullCards", [])}
                state0 = snapshot_state(be, bid)
                wv = CORE.world_view(vp["width"], vp["height"], dom["transform"])
                visible_ids = CORE.expected_visible_ids(state0["cards"], wv)
                candidates = choose_plain_card(state0, actual_view, visible_ids, FORMAL_PATH[-1][0], FORMAL_PATH[-1][1], dom_rects)
                drag_res = None; chosen_info = None; target = None
                rejected_targets = []
                for cand in candidates:
                    tgi = resolve_card_target(bp.page, cand["card"], actual_view, vp, dom_rects, target_mode="dom", dpr=1.0)
                    if not tgi.get("valid"):
                        rejected_targets.append({"cardId": cand["id"], "reasons": tgi.get("reasons"), "attempts": tgi.get("attempts")}); continue
                    chosen_info = {"cardId": cand["id"], "targetMode": tgi["mode"], "clientX": tgi["clientX"], "clientY": tgi["clientY"], "expectedDelta": cand["expectedDelta"], "clientDelta": cand["clientDelta"], "path": FORMAL_PATH, "resolver": {k:v for k,v in tgi.items() if k != "hit"}}
                    before_state = snapshot_state(be, bid)
                    dr = M.measure_drag(bp, target_id=cand["id"], start_point={"clientX": tgi["clientX"], "clientY": tgi["clientY"]}, target_mode="dom", path=FORMAL_PATH, view=actual_view, expected_delta=cand["expectedDelta"], state_reader=lambda: snapshot_state(be, bid), view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors)
                    after_state = snapshot_state(be, bid)
                    drag_res = dr
                    chosen_info["beforePosition"] = pos_of(card_by_id(before_state, cand["id"]))
                    chosen_info["afterPosition"] = pos_of(card_by_id(after_state, cand["id"]))
                    if not dr.get("ok") or not (dr.get("verification") or {}).get("formalStateVerified"):
                        rejected_targets.append({"cardId": cand["id"], "reasons": (dr.get("verification") or {}).get("reasons", []), "note": "verification failed; at most one retry on this sample is explicit in candidates list"})
                        drag_res["_rejected"] = rejected_targets
                    break
                if not chosen_info:
                    sample["invalidReasons"].append("no-valid-drag-target")
                    drag_res = {"ok": False, "error": "no-valid-drag-target", "rejectedTargets": rejected_targets[:20]}
                else:
                    dt = L.derive_action_timings("dragCard", drag_res.get("split") or {}, driver_wall_ms=drag_res.get("driverWallMs"))
                    sample["timings"]["dragCard"] = dt; sample["drag"] = {**chosen_info, "result": drag_res}; sample["actions"]["dragCard"] = drag_res
                    if not drag_res.get("ok") or dt.get("dragCardMs") is None: sample["invalidReasons"].append("dragCard-failed:" + str((drag_res.get("verification") or {}).get("reasons") or dt.get("reasons")))
                if bp.page_errors: sample["invalidReasons"].append("page-errors-after-drag")
                # --- reset board/view outside timing; same initial page state for pan
                be.reset_board(ds, bid, ds_view)
                bp.page.reload(wait_until="load", timeout=30000); wait_reload_board(bp); B.wait_board(bp.page, 30000)
                sample["beforePanWait"] = stable_board_after_reset(bp, be, bid, ds)
                # --- pan (real blank drag)
                before_pan_state = snapshot_state(be, bid)
                pan_res = M.measure_view_action(bp, "pan", state_reader=lambda: snapshot_state(be, bid), view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors)
                after_pan_state = snapshot_state(be, bid)
                pt = L.derive_action_timings("pan", pan_res.get("split") or {}, driver_wall_ms=pan_res.get("driverWallMs"))
                sample["timings"]["pan"] = pt; sample["actions"]["pan"] = pan_res
                if not pan_res.get("ok") or pt.get("panMs") is None: sample["invalidReasons"].append("pan-failed:" + str((pan_res.get("verification") or {}).get("reasons") or pt.get("reasons")))
                pan_diff = state_diff(before_pan_state, after_pan_state)
                sample["panStateDiff"] = pan_diff
                if pan_diff["changed"]:
                    allowed, why, evidence = image_settlement_only(pan_diff, before_pan_state, after_pan_state)
                    sample["panStateChangeClassification"] = {"allowedDisplayOnly": allowed, "reasons": why, "evidence": evidence}
                    if not allowed: sample["invalidReasons"].append("pan-mutated-board-state:" + ",".join(why[:4]))
                # --- reset view via reload outside timing; zoom from identity
                bp.page.reload(wait_until="load", timeout=30000); wait_reload_board(bp); B.wait_board(bp.page, 30000)
                sample["beforeZoomWait"] = stable_board_after_reset(bp, be, bid, ds)
                before_zoom_state = snapshot_state(be, bid)
                zoom_res, zt = measure_zoom_with_wheel_times(bp, zoom_steps=6, zoom_delta=-120.0, raw_cards=ds["cards"], state_reader=lambda: snapshot_state(be, bid), view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors)
                after_zoom_state = snapshot_state(be, bid)
                sample["timings"]["zoom"] = zt; sample["actions"]["zoom"] = zoom_res
                if not zoom_res.get("ok") or zt.get("zoomMs") is None: sample["invalidReasons"].append("zoom-failed:" + str((zoom_res.get("verification") or {}).get("reasons") or zt.get("reasons")))
                zoom_diff = state_diff(before_zoom_state, after_zoom_state)
                sample["zoomStateDiff"] = zoom_diff
                if zoom_diff["changed"]:
                    allowed, why, evidence = image_settlement_only(zoom_diff, before_zoom_state, after_zoom_state)
                    sample["zoomStateChangeClassification"] = {"allowedDisplayOnly": allowed, "reasons": why, "evidence": evidence}
                    if not allowed: sample["invalidReasons"].append("zoom-mutated-board-state:" + ",".join(why[:4]))
                # post-timing correctness observation for zoomed board
                try:
                    zview = K.parse_surface_transform(M.dom_geometry(bp)["transform"])
                    postz = collect_resources(bp, be, bid, ds["cards"], force_gc=False, label="formal-after-zoom")
                    sample["postZoomResources"] = {"view": zview, "layout": flatten_resources(postz), "pageErrors": postz.get("pageErrors")}
                except Exception as ex:
                    sample["errors"].append("post-zoom-observe:" + str(ex)[:220])
                # --- validity checks and mount values
                mv = mm if isinstance(mm, dict) else {}
                for k in ("boardFirstPaintMs", "boardStableMs", "boardDataReadyToPaintMs"):
                    if not isinstance(mv.get(k), (int, float)): sample["invalidReasons"].append("missing-mount-" + k)
                if sc == "L2":
                    imgs = ell_image_ready_summary(res0)
                    sample["images"] = imgs
                    if not (imgs and imgs.get("documentImagesInCardsReady", 0) > 0): sample["invalidReasons"].append("no-ready-image-in-visible-cards")
                if sample["errors"] or bp.page_errors:
                    sample["invalidReasons"].append("page-or-sample-errors")
                sample["pageErrors"] = list(bp.page_errors)[:30]
                sample["valid"] = not sample["invalidReasons"]
                sample["finishedAt"] = now_iso(); sample["elapsedSec"] = round(time.monotonic() - t_sample0, 3)
                sample["resourcesFlat"] = resf
            except Exception as ex:
                sample["errors"].append(str(ex)[:500]); sample["invalidReasons"].append("exception")
                sample["traceback"] = traceback.format_exc()[-3000:]; raw["errors"].append({"scenario": sc, "version": ver, "round": entry["round"], "error": str(ex)[:500]})
            finally:
                try:
                    if bp: bp.close()
                except Exception as ex:
                    raw["errors"].append({"scenario": sc, "version": ver, "cleanup": str(ex)[:250]})
                bp = None
            raw["samples"].append(sample); write_json(out / "raw.json", raw)
            print("SAMPLE", sc, ver, "round", entry["round"], "valid", sample.get("valid"), "reasons", sample.get("invalidReasons")[:4], "elapsed", sample.get("elapsedSec"), flush=True)
        if not a.smoke:
            raw["summary"] = L.summarize_formal_raw(raw) if hasattr(L, "summarize_formal_raw") else None
        write_json(out / "raw.json", raw)
    except Exception as ex:
        raw["meta"]["fatal"] = str(ex)[:900]; raw["meta"]["traceback"] = traceback.format_exc()[-5000:]
        raw["errors"].append({"fatal": str(ex)[:500]})
        write_json(out / "raw.json", raw)
        raise
    finally:
        try:
            if bp: bp.close()
        except Exception: pass
        try:
            if static: static.stop()
        except Exception: pass
        try:
            if static_b: static_b.stop()
        except Exception: pass
        try:
            if srv: srv.shutdown()
        except Exception: pass
        try:
            if be: be.stop()
        except Exception: pass
        try:
            if pw: pw.stop()
        except Exception: pass
        raw["meta"]["finishedAt"] = now_iso()
        try: write_json(out / "raw.json", raw)
        except Exception: pass
    if not a.smoke:
        summary = L.summarize_formal_raw(raw)
        for ver in ("B", "T"):
            vr = {"meta": {**raw["meta"], "version": ver, "buildIdentity": raw["meta"]["buildIdentities"][ver] if raw["meta"].get("buildIdentities") else raw["meta"].get("buildIdentity")},
                  "samples": [s for s in raw["samples"] if s.get("version") == ver], "errors": raw.get("errors", []), "generatedAt": raw.get("generatedAt")}
            write_json(out / ("performance-%s.json" % ver), vr)
        write_json(out / "performance-summary.json", summary)
    print("DONE", len(raw["samples"]), "samples", len(raw.get("errors", [])), "errors", "out", str(out), flush=True)
    return raw


def find_real_button(page, selectors, *, optional_text=None):
    """Return client CSS center of a visible DOM button; never dispatch DOM click, caller uses page.mouse.click."""
    return page.evaluate("""(a) => {
      let els = [];
      for (const s of a.selectors) { els = [...document.querySelectorAll(s)]; if (els.length) break; }
      if (!els.length && a.text) els = [...document.querySelectorAll('button,[role="button"]')].filter(e=>((e.innerText||e.textContent||'').includes(a.text)));
      for (const e of els) { const r=e.getBoundingClientRect(); const cs=getComputedStyle(e); if (r.width>1 && r.height>1 && cs.visibility!=='hidden' && cs.display!=='none' && r.bottom>0&&r.right>0&&r.top<innerHeight&&r.left<innerWidth) { const x=r.left+r.width/2,y=r.top+r.height/2; const hit=document.elementFromPoint(x,y); if(hit && (hit===e || e.contains(hit) || hit.contains(e))) return {x,y,rect:{left:r.left,top:r.top,width:r.width,height:r.height},sel:e.getAttribute('data-im')||e.getAttribute('data-target-mode')||e.tagName}; } }
      return null;
    }""", {"selectors": list(selectors or []), "text": optional_text})


def real_click(page, pt):
    page.mouse.move(pt["x"], pt["y"]); page.wait_for_timeout(25); page.mouse.click(pt["x"], pt["y"])


def gap_anchor_point(bp):
    """Blank gap between f00001 and f00002 in the fixed-visible/mixed grid; keeps zoom anchored near content center."""
    dom = M.dom_geometry(bp); v = K.parse_surface_transform(dom["transform"]); vp = dom["viewport"]
    return {"clientX": vp["left"] + v["x"] + 332.0 * v["scale"], "clientY": vp["top"] + v["y"] + 175.0 * v["scale"]}


def safe_gap_anchor_point(bp):
    """Anchor above the f00001/f00002 gap: at View All the gap is only ~2px; scan upward along that x until the
    pointer is on a true viewport/surface (no card/overlay). Keeps the left-center content in view after zoom-in."""
    dom = M.dom_geometry(bp); v = K.parse_surface_transform(dom["transform"]); vp = dom["viewport"]
    gx = vp["left"] + v["x"] + 332.0 * v["scale"]; gy = vp["top"] + v["y"] + 175.0 * v["scale"]
    for y in range(int(gy), int(vp["top"]) + 1, -2):
        hit = bp.page.evaluate("""(p)=>{const e=document.elementFromPoint(p.x,p.y); if(!e)return false; return !!(e.classList && (e.classList.contains('board-viewport')||e.classList.contains('board-surface')));}""", {"x": gx, "y": y})
        if hit: return {"clientX": gx, "clientY": float(y)}
    return gap_anchor_point(bp)


def top_center_anchor(bp):
    """After View All the card gaps are only ~2px; anchor zooming at the blank area just above the content,
    horizontally centered on the viewport so zoom-in reveals the top rows instead of drifting off-board."""
    dom = M.dom_geometry(bp); vp = dom["viewport"]
    cx = vp["left"] + vp["width"] * 0.5
    for dy in range(4, 160, 4):
        y = vp["top"] + dy
        hit = bp.page.evaluate("""(p)=>{const e=document.elementFromPoint(p.x,p.y); if(!e)return false; return !!(e.classList && (e.classList.contains('board-viewport')||e.classList.contains('board-surface')));}""", {"x": cx, "y": y})
        if hit: return {"clientX": cx, "clientY": y}
    return gap_anchor_point(bp)


def current_view(bp):
    dom = M.dom_geometry(bp)
    tr = dom.get("transform")
    if not tr or tr == "none":
        return None
    try: return K.parse_surface_transform(tr)
    except Exception: return None


def view_elapsed_since(bp, start_ms):
    try:
        now = bp.page.evaluate("() => performance.now()")
        return round(max(0.0, float(now) - float(start_ms)), 3)
    except Exception: return None


def make_resource_sample(bp, be, bid, *, label, elapsed, force_gc):
    state = snapshot_state(be, bid)
    res = collect_resources(bp, be, bid, state.get("cards", []), force_gc=force_gc, label=label)
    flat = flatten_resources(res)
    view = current_view(bp)
    snap = res.get("snapshot") or {}
    board_visible = bool(snap.get("ok") and snap.get("fullCards") is not None)
    out = {"label": label, "elapsedSec": round(elapsed, 3), "forcedGc": bool(force_gc), "ok": bool(res.get("ok")), "view": view,
           "boardVisible": board_visible, "snapshotCounts": {"liteDatasetCount": (snap.get("lite")[0].get("ds") or {}).get("liCardCount") if snap.get("lite") else None},
           "heapUsedBytes": flat.get("heapUsedBytes"), "heapTotalBytes": flat.get("heapTotalBytes"), "domNodes": flat.get("domNodes"),
           "liveDomNodes": flat.get("liveDomNodes"), "eventListeners": flat.get("eventListeners"), "fullMounted": flat.get("fullMounted"),
           "litePainted": flat.get("litePainted"), "expectedVisible": flat.get("expectedVisible"), "missingCount": flat.get("missingCount"),
           "duplicateCount": flat.get("duplicateCount"), "pageErrors": len(getattr(bp, "page_errors", [])), "selection": state.get("selection", []),
           "raw": res}
    return out


def run_short_check(a):
    duration = float(a.duration)
    if duration > 300: raise SystemExit("short-check duration must be <= 300 seconds (this round ~180s only)")
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    R.EVIDENCE = out / "run-evidence"; (R.EVIDENCE / "runtime").mkdir(parents=True, exist_ok=True); (R.EVIDENCE / "fixtures").mkdir(parents=True, exist_ok=True)
    raw = {"meta": {"startedAt": now_iso(), "kind": "phase3b-final-short-memory-check", "entry": "phase3b_f_lightweight.py --mode short-check", "durationRequestedSec": duration,
                    "viewport": list(VIEWPORT), "dpr": 1, "backendSrc": str(Path(a.backend_src).resolve()), "distT": str(Path(a.dist_t).resolve()),
                    "isTauriRelease": False, "oneBrowserContextOnePage": True, "noRefreshInLoop": True}, "operations": [], "cleanupOps": [], "resourceSamples": [], "errors": []}
    be = srv = pw = bp = None; static = None
    try:
        R.BACKEND_PY = Path(a.backend_py) if a.backend_py else R.BACKEND_PY
        static = R.StaticServer(Path(a.dist_t).resolve(), port=0)
        be = R.Backend(data_dir=out / "backend-data", port=0); be.start(Path(a.backend_src).resolve())
        srv = R.start_fake_provider(); be.seed_fake(srv.server_port)
        atts, upload_res = Attach.prepare(be)
        raw["meta"]["attachmentUpload"] = {"images": len(atts.get("images", [])), "files": len(atts.get("files", [])), "raw": upload_res}
        ds = dataset_for("L2", atts); raw["meta"]["dataset"] = dataset_summary(ds, atts)
        raw["meta"]["buildIdentity"] = make_identity("T", Path(a.dist_t).resolve(), a.expected_dist_t)
        pw = sync_playwright().start()
        bid = discover_topic_board(be, Path(a.dist_t).resolve(), static.url, pw); raw["meta"]["activeBoardId"] = bid
        be.reset_board(ds, bid, VIEW)
        bp = B.ServedProduction(pw, Path(a.dist_t).resolve(), static.url, be.token, viewport=VIEWPORT, dpr=1, headless=True, view=VIEW, board_id=bid, backend_port=be.port)
        M.prepare_probes(bp); raw["meta"]["initialWait"] = stable_board_after_reset(bp, be, bid, ds, wait_ratio=True); M.wait_frames(bp, 3)
        state_reader = lambda: snapshot_state(be, bid)
        view_reader = lambda: M.dom_view(bp)
        errors_reader = lambda: bp.page_errors
        # initial stable state
        t_start = time.monotonic(); deadline = t_start + duration
        raw["meta"]["loopStartMonotonic"] = t_start
        h0 = make_resource_sample(bp, be, bid, label="H0", elapsed=0.0, force_gc=True)
        raw["resourceSamples"].append(h0); raw["meta"]["h0View"] = h0.get("view"); raw["meta"]["h0Selection"] = h0.get("selection")
        next_milestone = 60.0; mid_index = 0
        cycle = ["pan", "zoomOut", "liteDrag", "restoreZoom", "normalDrag", "viewAll", "restoreNormal", "enterConversation", "reenterBoard"]
        op_idx = 0

        drag_parity = {"liteDrag": 1, "normalDrag": 1}
        def clear_selection_real():
            pt = bp.page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); if(!vp)return null; const r=vp.getBoundingClientRect(); for(let y=r.top+8;y<r.bottom-8;y+=7){for(let x=r.left+8;x<r.right-8;x+=7){const e=document.elementFromPoint(x,y); if(e&&(e===vp||(e.classList&&e.classList.contains('board-surface')))) return {x,y};}} return null; }""")
            if pt:
                bp.page.mouse.move(pt["x"], pt["y"]); bp.page.wait_for_timeout(15); bp.page.mouse.click(pt["x"], pt["y"]); bp.page.wait_for_timeout(180)
            return bool(pt)

        def base_op(kind):
            return {"index": op_idx, "kind": kind, "startedAt": now_iso(), "elapsedSec": round(time.monotonic()-t_start, 3), "success": False, "invalid": False}

        def run_op(kind):
            nonlocal op_idx
            op = base_op(kind); op_idx += 1; st = time.monotonic()
            try:
                if kind == "pan":
                    before_view = current_view(bp); before_state = state_reader()
                    r = M.measure_view_action(bp, "pan", state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader)
                    after_state = state_reader()
                    op.update({"success": bool(r.get("ok")), "beforeView": r.get("beforeView") or before_view, "afterView": r.get("afterView") or current_view(bp),
                               "verification": r.get("verification"), "beforeStateSha256": state_fingerprint(before_state), "afterStateSha256": state_fingerprint(after_state),
                               "failureReason": None if r.get("ok") else str((r.get("verification") or {}).get("reasons") or r.get("error") or "pan verification failed"), "raw": r})
                elif kind == "zoomOut":
                    v0 = current_view(bp); n = L.zoom_steps_for_target(v0["scale"], 0.38, 120.0) if v0 else None
                    r, timing = measure_zoom_with_wheel_times(bp, zoom_steps=n, zoom_delta=120.0, raw_cards=state_reader().get("cards", []), state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader, start_point=gap_anchor_point(bp))
                    v1 = current_view(bp); lite = bp.page.evaluate("()=>{const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); return c?Number(c.dataset.liCardCount||0):0;}")
                    op.update({"success": bool(r.get("ok") and v1 and v1["scale"] < 0.45), "beforeView": v0, "afterView": v1, "litedPaintedCount": lite, "verification": r.get("verification"), "timing": timing,
                               "failureReason": None if r.get("ok") else str((r.get("verification") or {}).get("reasons") or r.get("error") or "zoom-out failed"), "raw": r})
                elif kind == "restoreZoom":
                    v0 = current_view(bp); n = L.zoom_steps_for_target(v0["scale"], 1.0, -120.0) if v0 else None
                    r, timing = measure_zoom_with_wheel_times(bp, zoom_steps=n, zoom_delta=-120.0, raw_cards=state_reader().get("cards", []), state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader, start_point=gap_anchor_point(bp))
                    v1 = current_view(bp)
                    op.update({"success": bool(r.get("ok") and v1 and 0.85 <= v1["scale"] <= 1.15), "beforeView": v0, "afterView": v1, "verification": r.get("verification"), "timing": timing,
                               "failureReason": None if r.get("ok") else str((r.get("verification") or {}).get("reasons") or r.get("error") or "restore zoom failed"), "raw": r})
                elif kind == "restoreNormal":
                    v0 = current_view(bp); n = L.zoom_steps_for_target(v0["scale"], 1.0, -120.0) if v0 else None
                    r, timing = measure_zoom_with_wheel_times(bp, zoom_steps=n, zoom_delta=-120.0, raw_cards=state_reader().get("cards", []), state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader, start_point=safe_gap_anchor_point(bp))
                    v1 = current_view(bp)
                    op.update({"success": bool(r.get("ok") and v1 and 0.85 <= v1["scale"] <= 1.15), "beforeView": v0, "afterView": v1, "verification": r.get("verification"), "timing": timing,
                               "failureReason": None if r.get("ok") else str((r.get("verification") or {}).get("reasons") or r.get("error") or "restore normal failed"), "raw": r})
                elif kind in ("liteDrag", "normalDrag"):
                    view0 = current_view(bp); dom = M.dom_geometry(bp); vp = dom.get("viewport"); dom_rects = {x["id"]: x for x in dom.get("fullCards", [])}
                    state0 = state_reader(); wv = CORE.world_view(vp["width"], vp["height"], dom["transform"]); vis = CORE.expected_visible_ids(state0["cards"], wv)
                    sign = drag_parity[kind]
                    base_path = SHORT_DRAG_PATH if kind == "liteDrag" else SHORT_DORMAL_PATH
                    path = [(dx * sign, dy * sign) for dx, dy in base_path]
                    client_dx = path[-1][0]
                    cands = choose_plain_card(state0, view0, vis, client_dx, 0.0, dom_rects)
                    target = None; tgi = None; rejected = []; chosen = None
                    for cand in cands:
                        if kind == "liteDrag" and cand["id"] in dom_rects: rejected.append({"cardId": cand["id"], "reasons": ["expected-lite-but-DOM-mounted"]}); continue
                        if kind == "normalDrag" and cand["id"] not in dom_rects: continue
                        ti = resolve_card_target(bp.page, cand["card"], view0, vp, dom_rects, target_mode=("lite" if kind == "liteDrag" else "dom"), dpr=1.0)
                        if not ti.get("valid"): rejected.append({"cardId": cand["id"], "reasons": ti.get("reasons")}); continue
                        # For lite target if elementFromPoint resolves to the same card promoted to DOM, still a valid lite entry path was found via formula; record actual mode from original layer.
                        chosen = cand; tgi = ti; break
                    if not chosen or not tgi:
                        op.update({"success": False, "failureReason": "no-valid-visible-target", "rejectedTargets": rejected[:10], "scale": view0.get("scale")}); return op
                    before_state = state_reader(); before_pos = pos_of(card_by_id(before_state, chosen["id"]))
                    r = M.measure_drag(bp, target_id=chosen["id"], start_point={"clientX": tgi["clientX"], "clientY": tgi["clientY"]}, target_mode=("lite" if kind == "liteDrag" else "dom"), path=path, view=view0, expected_delta=chosen["expectedDelta"], state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader)
                    after_state = state_reader(); after_pos = pos_of(card_by_id(after_state, chosen["id"])); ver = r.get("verification") or {}
                    dt = L.derive_action_timings("dragCard", r.get("split") or {}, driver_wall_ms=r.get("driverWallMs"))
                    success = bool(r.get("ok") and ver.get("formalStateVerified"))
                    reason = None if success else str(ver.get("reasons") or r.get("error") or dt.get("reasons") or "drag failed")
                    drag_parity[kind] = -sign
                    clear_selection_real()
                    op.update({"targetCardId": chosen["id"], "targetMode": ("lite" if kind == "liteDrag" else "dom"), "scale": float(view0["scale"]),
                               "beforePosition": before_pos, "afterPosition": after_pos, "expectedDelta": list(chosen["expectedDelta"]), "actualDelta": ver.get("delta"), "dragSign": sign,
                               "clientDelta": list(chosen["clientDelta"]), "targetPoint": {"clientX": tgi["clientX"], "clientY": tgi["clientY"]}, "path": path, "rejectedBefore": rejected[:5],
                               "viewPanned": not bool(ver.get("panUnchanged")), "success": success, "failureReason": reason, "verification": ver, "timing": dt, "raw": r})
                elif kind == "viewAll":
                    v0 = current_view(bp); before_state = state_reader()
                    pt = find_real_button(bp.page, ['[data-im="view-all"]', '[data-im="board-more-view-all"]'], optional_text="查看全部")
                    if not pt:
                        op.update({"success": False, "failureReason": "view-all-button-not-found", "beforeView": v0}); return op
                    r = M.measure_view_action(bp, "viewAll", start_point={"clientX": pt["x"], "clientY": pt["y"]}, raw_cards=before_state.get("cards", []), state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader)
                    after_state = state_reader(); v1 = current_view(bp)
                    op.update({"success": bool(r.get("ok")), "beforeView": v0, "afterView": v1, "button": pt, "verification": r.get("verification"), "raw": r,
                               "failureReason": None if r.get("ok") else str((r.get("verification") or {}).get("reasons") or r.get("error") or "viewAll failed")})
                elif kind in ("enterConversation", "reenterBoard"):
                    before_state = state_reader(); sel = ("[data-target-mode=\"conversation\"]" if kind == "enterConversation" else "[data-target-mode=\"interactive\"]")
                    pt = find_real_button(bp.page, [sel]);
                    if not pt:
                        op.update({"success": False, "failureReason": "mode-switch-button-not-found"}); return op
                    real_click(bp.page, pt)
                    if kind == "enterConversation":
                        bp.page.wait_for_function("()=>!document.querySelector('.board-surface') && !![...document.querySelectorAll('button')].find(b=>b.innerText && b.innerText.includes('QIO')) || !document.querySelector('.board-surface')", timeout=15000)
                        visible = bp.page.evaluate("()=>!document.querySelector('.board-surface')")
                        after_state = state_reader()
                        op.update({"success": bool(visible and state_fingerprint(before_state) == state_fingerprint(after_state)), "button": pt, "boardSurfaceVisible": not visible,
                                   "failureReason": None if visible else "interactive board did not unmount on conversation mode"})
                    else:
                        bp.page.wait_for_function("()=>!!document.querySelector('.board-surface')", timeout=30000)
                        bp.page.wait_for_function("()=>document.querySelectorAll('[data-im=\"card\"][data-card-id]').length + (Number((document.querySelector('canvas[data-im=\"board-lite-canvas\"]')||{}).dataset?.liCardCount)||0) > 0", timeout=30000)
                        M.wait_frames(bp, 3); after_state = state_reader()
                        op.update({"success": bool(state_fingerprint(before_state) == state_fingerprint(after_state)), "button": pt, "view": current_view(bp),
                                   "failureReason": None if state_fingerprint(before_state) == state_fingerprint(after_state) else "board data fingerprint changed across conversation roundtrip"})
            except Exception as ex:
                op["success"] = False; op["failureReason"] = str(ex)[:300]; op["traceback"] = traceback.format_exc()[-1800:]; raw["errors"].append({"op": kind, "index": op["index"], "error": str(ex)[:400]})
            op["durationMs"] = round((time.monotonic() - st) * 1000.0, 3)
            return op

        raw["meta"]["loopStartIso"] = now_iso()
        steps = 0
        while time.monotonic() < deadline:
            kind = cycle[steps % len(cycle)]
            op = run_op(kind)
            raw["operations"].append(op)
            steps += 1
            now = time.monotonic(); elapsed = now - t_start
            while mid_index < 2 and elapsed >= next_milestone and now < deadline:
                mid_index += 1; label = "M%d" % mid_index
                ms = make_resource_sample(bp, be, bid, label=label, elapsed=elapsed, force_gc=False)
                raw["resourceSamples"].append(ms); next_milestone = 60.0 * (mid_index + 1)
            if steps % 7 == 0:
                write_json(out / "short-raw.partial.json", raw)
                print("SHORT", round(elapsed, 1), "s", steps, "ops", kind, op.get("success"), op.get("failureReason"), flush=True)
            if time.monotonic() >= deadline: break
            rem_ms = (deadline - time.monotonic()) * 1000.0
            gap_ms = min(450.0, max(0.0, rem_ms))
            if gap_ms > 25: bp.page.wait_for_timeout(gap_ms)
        raw["meta"]["loopElapsedSec"] = round(time.monotonic() - t_start, 3)
        # Post-deadline cleanup (not counted as on-budget successes): clear selection and restore same normal view for H0 vs E.
        before_cleanup_state = state_reader(); before_cleanup_view = current_view(bp)
        try:
            if before_cleanup_state.get("selection"):
                # click a real blank point to clear selection
                blank = bp.page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(let y=r.top+10;y<r.bottom-10;y+=11) for(let x=r.left+10;x<r.right-10;x+=11){const e=document.elementFromPoint(x,y); if(e&&e.classList&&(e.classList.contains('board-viewport')||e.classList.contains('board-surface'))) return {x,y};} return null; }""")
                if blank:
                    bp.page.mouse.move(blank["x"], blank["y"]); bp.page.mouse.click(blank["x"], blank["y"]); M.wait_frames(bp, 2)
            # zoom back to 1.x if needed
            vcur = current_view(bp)
            if vcur and not (0.9 <= vcur["scale"] <= 1.1):
                n = L.zoom_steps_for_target(vcur["scale"], 1.0, -120.0)
                if n is not None and n > 0:
                    M.measure_view_action(bp, "zoom", start_point=safe_gap_anchor_point(bp), raw_cards=state_reader().get("cards", []), state_reader=state_reader, view_reader=view_reader, page_errors_reader=errors_reader, zoom_steps=int(min(30, n)), zoom_delta=-120.0)
            # pan view with real blank drag back toward H0 view if offset is large (repeat bounded).
            target_view = raw["meta"].get("h0View") or VIEW
            for _ in range(4):
                vcur = current_view(bp)
                if not vcur: break
                dx = float(target_view.get("x", 0)) - float(vcur.get("x", 0)); dy = float(target_view.get("y", 0)) - float(vcur.get("y", 0))
                if abs(dx) < 2 and abs(dy) < 2: break
                blank = bp.page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for(let y=r.top+12;y<r.bottom-12;y+=13) for(let x=r.left+12;x<r.right-12;x+=13){const e=document.elementFromPoint(x,y); if(e&&e.classList&&(e.classList.contains('board-viewport')||e.classList.contains('board-surface'))) return {x,y,x2:Math.min(r.right-8,Math.max(r.left+8,x)),y2:Math.min(r.bottom-8,Math.max(r.top+8,y))};} return null; }""")
                if not blank: break
                # limit each drag to a viewport-spanning first segment; may need multiple passes for big offsets.
                step_dx = max(-min(blank["x"]-10, 500), min(dx, 500)); step_dy = max(-min(blank["y"]-10, 250), min(dy, 250))
                sx, sy = blank["x"], blank["y"]
                bp.page.mouse.move(sx, sy); bp.page.wait_for_timeout(30); bp.page.mouse.down(); bp.page.wait_for_timeout(20)
                for i in range(1, 6):
                    bp.page.mouse.move(sx + step_dx * i / 5.0, sy + step_dy * i / 5.0); bp.page.wait_for_timeout(18)
                bp.page.mouse.up(); M.wait_frames(bp, 2); bp.page.wait_for_timeout(120)
            raw["meta"]["cleanupViewAfter"] = current_view(bp); raw["meta"]["cleanupSelectionAfter"] = state_reader().get("selection")
        except Exception as ex:
            raw["errors"].append({"cleanup": str(ex)[:300]})
        e_elapsed = round(time.monotonic() - t_start, 3)
        end_sample = make_resource_sample(bp, be, bid, label="E", elapsed=e_elapsed, force_gc=True)
        raw["resourceSamples"].append(end_sample)
        raw["meta"]["finishedAt"] = now_iso(); raw["meta"]["elapsedSec"] = e_elapsed
        raw["meta"]["pageErrors"] = list(bp.page_errors)[:50]
        summary = L.summarize_short_check(duration_requested_s=duration, elapsed_s=e_elapsed, exit_reason="deadline" if e_elapsed >= duration else "early-exit", operations=raw["operations"], page_errors=list(bp.page_errors), resource_samples=raw["resourceSamples"], fatal_error=None, deadline_reached=e_elapsed >= duration, cleanup_ops=[])
        # annotate target mode and lite-drag concrete counts from the actual records
        raw["summary"] = summary
        write_json(out / "short-raw.json", raw); write_json(out / "short-summary.json", summary)
    except Exception as ex:
        raw["meta"]["fatalError"] = str(ex)[:900]; raw["meta"]["traceback"] = traceback.format_exc()[-4000:]; raw["errors"].append({"fatal": str(ex)[:500]})
        try: write_json(out / "short-raw.json", raw)
        except Exception: pass
        raise
    finally:
        try:
            if bp: bp.close()
        except Exception: pass
        try:
            if static: static.stop()
        except Exception: pass
        try:
            if srv: srv.shutdown()
        except Exception: pass
        try:
            if be: be.stop()
        except Exception: pass
        try:
            if pw: pw.stop()
        except Exception: pass
    print("SHORT DONE", summary.get("elapsedSec"), "ops", summary.get("totalOps"), "success", summary.get("successfulOps"), "failed", summary.get("failedOps"), "conclusion", (summary.get("conclusion") or {}).get("shortTermCheck"), flush=True)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("formal", "short-check", "smoke"), default="formal")
    ap.add_argument("--dist-b", default=r"D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-B")
    ap.add_argument("--dist-t", default=r"D:/qio-dev/QIO_Phase3B_Closeout/build/T")
    ap.add_argument("--expected-dist-b", default="cf6109f3f97f033b04ca1a1c7813af73ec87649c7c3776d86497efddd04e98c1")
    ap.add_argument("--expected-dist-t", default="efec55a3abf4613f101763b81352b91d625c123a3bfc43bfcfa57bea04b25c9c")
    ap.add_argument("--backend-src", default=str(Path(__file__).resolve().parents[4] / "backend" / "src"))
    ap.add_argument("--backend-py", default=str(r"D:/qio-dev/qio/backend/.venv/Scripts/python.exe"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--scenarios", default="L1,L2,L3")
    ap.add_argument("--duration", type=float, default=180.0)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--task", default="")
    a = ap.parse_args(); a.scenarios = tuple(x for x in a.scenarios.split(",") if x); a.smoke = a.smoke or a.mode == "smoke"
    if a.mode in ("formal", "smoke"): return run_formal(a)
    return run_short_check(a)


if __name__ == "__main__":
    main()
