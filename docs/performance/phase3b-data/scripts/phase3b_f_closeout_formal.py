# -*- coding: utf-8 -*-
"""Agent F closeout formal browser matrix runner (production dist + real backend + local fake provider).

- Strict B->T->T->B alternating valid samples (1 warmup per version/scenario then 10 valid per version).
- fixed-visible(100..2000, fixed 20 visible), density(1000 total visible 12..1000 + 2000 all), mixed(100/250/500).
- Real page.mouse drag/pan/zoom/view-all; drag verified against real backend formal card coordinates after save.
- Timing separated from screenshots/heaps/geometry: only mouse/pointer/rAF recorded in timed region.
- No production code edits; no store method used to drive or produce expected answers.
"""
from __future__ import annotations
import os, sys, json, time, argparse, traceback, shutil, math, re, datetime, hashlib
from pathlib import Path
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path: sys.path.insert(0, str(HERE))
import phase3b_f_core as CORE, phase3b_f_fixtures as FX, phase3b_f_runtime as R, phase3b_f_browser as B, phase3b_f_formal as F
import phase3b_f_closeout as CL, phase3b_f_closeout_fixtures as FF
from playwright.sync_api import sync_playwright

def card_map(cards): return {c['id']: c for c in cards}
def group_sig(state): return sorted((str(g.get('id')), tuple(sorted(str(x) for x in (g.get('members') or g.get('cardIds') or []))), bool(g.get('collapsed')), str(g.get('name'))) for g in state.get('groups', []) if isinstance(g, dict))
def link_ids(state): return sorted(str(l.get('id')) for l in state.get('links', []) if isinstance(l, dict))

def find_drag_target(page, ds, wv, mode='auto'):
    """Choose a raw dataset card + real client point. DOM cards are hit-tested via elementFromPoint;
    for low-zoom lite Canvas, projected raw geometry is used and elementFromPoint decides whether the
    point is a safe Canvas/card hit. Does not call production picker."""
    cards = [c for c in ds['cards'] if float(c.get('w', 0)) > 0 and float(c.get('h', 0)) > 0]
    vp = wv['viewportCss']
    dom_hint = page.evaluate("()=>document.querySelectorAll('[data-im=\"card\"][data-card-id]').length")
    if dom_hint > 0:
        safe = CL.find_safe_card_point(page, candidate_ids=None, prefer='largest')
        if safe and safe.get('found'):
            hit = CL.safe_point_info(page, safe['point']['x'], safe['point']['y'])
            return {'id': safe['id'], 'clientX': safe['point']['x'], 'clientY': safe['point']['y'], 'source': 'dom-safe-point', 'hit': hit.get('el'), 'domCards': dom_hint, 'liteOnly': False}
    # Lite/Canvas or no unoccluded DOM card: evaluate raw candidates, nearest neighbors by projected rects
    cands = []
    skip = ['.window-chrome', '[role="dialog"]', '[data-iw-chrome-tools]', '[data-im="board-toolbar"]', '.ic-dock', '.input-pill', 'button', 'input', 'textarea', 'select', 'a']
    for c in cards:
        x = vp['left'] + wv['tx'] + float(c['x']) * wv['scale']; y = vp['top'] + wv['ty'] + float(c['y']) * wv['scale']; w = float(c['w']) * wv['scale']; h = float(c['h']) * wv['scale']
        if w < 12 or h < 10: continue
        if x < vp['left'] + 14 or x + w > vp['right'] - 14 or y < vp['top'] + 14 or y + h > vp['bottom'] - 14: continue
        cands.append({'id': c['id'], 'x': x, 'y': y, 'w': w, 'h': h, 'area': w * h})
    # prefer isolated large cards; for grid cells same size take earliest whose hit is not another card
    cands.sort(key=lambda a: (-a['area'], a['id']))
    for c in cands[:80]:
        for fx, fy in ((0.5, 0.5), (0.45, 0.55), (0.55, 0.45), (0.4, 0.5), (0.6, 0.5), (0.5, 0.35), (0.5, 0.65)):
            px = c['x'] + c['w'] * fx; py = c['y'] + c['h'] * fy
            h = CL.safe_point_info(page, px, py)
            if not h.get('ok'): continue
            el = h['el']; tag = el.get('tag'); cls = el.get('cls', ''); im = el.get('im')
            if any(k in cls.lower() for k in ('toolbar', 'dock', 'input-pill', 'window-chrome')) or el.get('occluder'): continue
            # skip if another DOM card is hit and it is not this raw card
            if im == 'card' and el.get('cardId') and el.get('cardId') != c['id']: continue
            if el.get('cardId') and el.get('cardId') != c['id']: continue
            # ensure point is within this card projected rect and inside viewport, hits either canvas/viewport/own card
            ok_hit = (im == 'board-lite-canvas') or tag == 'CANVAS' or im == 'card' or ('board-viewport' in cls) or ('board-surface' in cls) or 'board-canvas' in cls or 'board-lite' in cls
            if not ok_hit: continue
            # choose only isolated centers: no other card projected rect contains this point
            pxw = (px - vp['left'] - wv['tx']) / wv['scale']; pyw = (py - vp['top'] - wv['ty']) / wv['scale']
            overlap = [o['id'] for o in cands if o['id'] != c['id'] and o['x'] - 1 <= px <= o['x'] + o['w'] + 1 and o['y'] - 1 <= py <= o['y'] + o['h'] + 1]
            if overlap: continue
            cands_only = True
            return {'id': c['id'], 'clientX': px, 'clientY': py, 'source': 'lite-or-dom-projected-safe-point', 'hit': h.get('el'), 'domCards': dom_hint, 'liteOnly': dom_hint == 0, 'projectedRect': {'x': c['x'], 'y': c['y'], 'w': c['w'], 'h': c['h']}}
    return None

def wait_saved(be, bid, target_id, before_card, before_state, timeout=12.0, pump_page=None):
    """Poll real backend until drag persisted (same board seq advances & target x/y changed) and browser says saved.
    IMPORTANT: the page context uses a Python route handler for port rewrite; Playwright sync callbacks only run during a Playwright call.
    Therefore each poll pumps the page with wait_for_timeout (never bare time.sleep), so the PUT is continued and delivered."""
    t0 = time.monotonic(); last = None; moved_seen = False; after = None
    while time.monotonic() - t0 < timeout:
        try:
            resp = be.req('/api/interactive/boards/%s/state' % bid); st = resp.get('state', {}); cm = card_map(st.get('cards', [])); cur = cm.get(target_id); last = st
            if cur is not None:
                dx = float(cur['x']) - float(before_card['x']); dy = float(cur['y']) - float(before_card['y'])
                if abs(dx) > 1.0 or abs(dy) > 1.0:
                    moved_seen = True; after = {'state': st, 'delta': {'dx': dx, 'dy': dy}}; break
        except Exception as ex: last = {'error': str(ex)[:220]}
        if pump_page is not None:
            try: pump_page.wait_for_timeout(250)
            except Exception: time.sleep(0.25)
        else: time.sleep(0.25)
    wait_ms = round((time.monotonic() - t0) * 1000, 2)
    out = {'savedWaitMs': wait_ms, 'savedPersisted': moved_seen}
    if after:
        st = after['state']; bc = card_map(before_state.get('cards', [])); ac = card_map(st.get('cards', [])); added = sorted(set(ac) - set(bc)); removed = sorted(set(bc) - set(ac)); group_same = group_sig(before_state) == group_sig(st); links_same = link_ids(before_state) == link_ids(st)
        out.update({'formalDelta': after['delta'], 'addedCards': added, 'removedCards': removed, 'cardCountBefore': len(bc), 'cardCountAfter': len(ac), 'groupMembershipUnchanged': group_same, 'linkIdsUnchanged': links_same, 'seqAfter': resp.get('seq')})
    return out

def measure_drag_backend(bp, be, bid, ds, wv, target):
    """Real mouse drag of a card at computed safe coordinates; verify DOM/target/card formal state and persistence."""
    page = bp.page; tid = target['id']
    before_state = be.req('/api/interactive/boards/%s/state' % bid)['state']; bc = card_map(before_state.get('cards', []))[tid]
    before_dom = CL.capture_formal(page, [tid]); before_surf = CL.surface_info(page)
    m0 = CL.perf_metrics_delta(page)
    path = [(-6 * i, -4 * i) for i in range(1, 11)]
    res = CL._mouse_drag(page, target['clientX'], target['clientY'], path)
    m1 = CL.perf_metrics_delta(page)
    after_dom = CL.capture_formal(page, [tid]); after_surf = CL.surface_info(page)
    saved = wait_saved(be, bid, tid, bc, before_state, pump_page=page)
    # extra small settle wait for UI saved indicator, outside timing (pump Playwright loop too)
    page.wait_for_timeout(250)
    page_state = page.evaluate("()=>({save: (document.querySelector('[data-iw-chrome-save]')||{}).getAttribute ? document.querySelector('[data-iw-chrome-save]').getAttribute('aria-label') : null, mapping: document.querySelectorAll('[data-im=\"card\"][data-card-id]').length, groups: document.querySelectorAll('[data-im=\"group\"][data-group-id]').length})")
    new_errors = list(bp.page_errors)
    formal_ok = bool(saved.get('savedPersisted'))
    dom_b = before_dom['rects'].get(tid); dom_a = after_dom['rects'].get(tid)
    dom_moved = bool(dom_b and dom_a and (abs(dom_a['x'] - dom_b['x']) > 1.0 or abs(dom_a['y'] - dom_b['y']) > 1.0))
    view_unchanged = bool(before_surf['transform'] == after_surf['transform'])
    no_new = not saved.get('addedCards') and not saved.get('removedCards'); groups_ok = bool(saved.get('groupMembershipUnchanged')); links_ok = bool(saved.get('linkIdsUnchanged'))
    ok = bool(res['pointerDownSeen'] and res['pointerUpSeen'] and res['eventMs'] is not None and formal_ok and saved['formalDelta']['dx'] * path[-1][0] > 0 and saved['formalDelta']['dy'] * path[-1][1] > 0 and view_unchanged and no_new and groups_ok and links_ok and not new_errors)
    return {'kind': 'dragCard', 'valid': ok, 'targetId': tid, 'targetSource': target.get('source'), 'targetHit': target.get('hit'), 'targetClient': {'x': target['clientX'], 'y': target['clientY']}, 'domBefore': dom_b, 'domAfter': dom_a, 'domMoved': dom_moved, 'transformBefore': before_surf['transform'], 'transformAfter': after_surf['transform'], 'panUnchanged': view_unchanged, 'pointerDownSeen': res['pointerDownSeen'], 'pointerUpSeen': res['pointerUpSeen'], 'driverWallMs': res['driverWallMs'], 'eventMs': res['eventMs'], 'inputTrajectoryMs': res['eventMs'], 'inputPath': path, 'holdMs': res['holdMs'], 'moveGapMs': res['moveGapMs'], 'trailingWaitMs': res['trailingWaitMs'], 'driverLongTasksMs': res['driverLongTasksMs'], 'frames': res['frames'], 'perfDelta': CL.diff_metrics(m0, m1), 'businessVerification': saved, 'noNewPageErrors': not new_errors, 'pageSaveLabel': page_state.get('save'), 'domCardMappingCount': page_state.get('mapping'), 'domGroupCount': page_state.get('groups'), 'timingNote': 'driverWallMs = pre-move 40ms + pointerdown..pointerup eventMs + trailing 120ms; input trajectory fixed 10 steps * (-6,-4) CSS px at 16ms spacing; savedWaitMs excluded from timing'}

def measure_pan_v(bp):
    p = CL.measure_pan(bp.page); p['frames'].pop('timeline', None); p['frames'].pop('intervals', None); return p
def measure_zoom_v(bp):
    z = CL.measure_zoom(bp.page); z['frames'].pop('timeline', None); z['frames'].pop('intervals', None); return z
def measure_viewall_v(bp, ds):
    v = CL.measure_view_all(bp.page, expect_all=ds); v['frames'].pop('timeline', None); v['frames'].pop('intervals', None); return v

def scenario_specs(matrix, mixed_att=None, only=''):
    specs = []
    if matrix in ('fixedvisible', 'all'):
        for n in (100, 250, 500, 1000, 2000): specs.append({'name': 'fv%d' % n, 'dataset': (lambda n=n: FX.make_fixedvisible(n)), 'view': {'x': 0, 'y': 0, 'scale': 1}, 'actions': ['dragCard', 'pan', 'zoom', 'viewAll'], 'setupViewAll': False})
    if matrix in ('density', 'all'):
        for label, sc in [('d12', 1.8), ('d20', 1.4), ('d56', .75), ('d90', .6), ('d255', .36)]: specs.append({'name': 'density1000_' + label, 'dataset': lambda: FX.make_density(1000), 'view': {'x': 0, 'y': 0, 'scale': sc}, 'actions': ['dragCard', 'pan', 'zoom', 'viewAll'], 'setupViewAll': False})
        specs.append({'name': 'density1000_d1000_viewall', 'dataset': lambda: FX.make_density(1000), 'view': {'x': 0, 'y': 0, 'scale': 1}, 'setupViewAll': True, 'actions': ['dragCard', 'pan', 'zoom']})
        specs.append({'name': 'density2000_d2000_viewall', 'dataset': lambda: FX.make_density(2000), 'view': {'x': 0, 'y': 0, 'scale': 1}, 'setupViewAll': True, 'actions': ['dragCard', 'pan', 'zoom']})
    if matrix in ('mixed', 'all'):
        for n in (100, 250, 500): specs.append({'name': 'mixed%d' % n, 'dataset': (lambda n=n: FF.make_mixed_closeout(n, mixed_att)), 'view': {'x': 0, 'y': 0, 'scale': 1}, 'actions': ['dragCard', 'pan', 'zoom', 'viewAll'], 'setupViewAll': False})
    if only: specs = [s for s in specs if s['name'] in only.split(',')]
    return specs

def observe_accounting(page, bp, ds):
    snap = page.evaluate((HERE / 'phase3b_f_observer_snapshot.js').read_text(encoding='utf-8'))
    if not snap.get('ok'): return {'ok': False, 'snapshot': snap}
    wv = CORE.world_view(snap['viewport']['w'], snap['viewport']['h'], snap['transform'])
    full_ids = [c['id'] for c in snap.get('fullCards', [])]
    lite_ids = []; px = None; lite_err = None
    if snap.get('lite'):
        try:
            px = bp.canvas_sample()
            if px.get('nonzeroPixels'):
                le = bp.canvas_card_sample(ds['cards'], CORE.parse_transform(snap['transform']), snap['viewport']); lite_ids = le.get('paintedIds', []); lite_err = le.get('evidence')
            else: lite_ids = []
        except Exception as ex: lite_err = str(ex)[:200]
    acc = CORE.evaluate_render_accounting(ds['cards'], wv, full_ids, lite_ids, [])
    acc['worldViewFromDOM'] = wv; acc['canvasSample'] = px; acc['liteEvidence'] = lite_err; acc['domNodes'] = snap.get('nodes'); acc['snapshotAt'] = snap.get('at')
    return {'ok': True, 'accounting': acc, 'snapshotLite': snap.get('lite'), 'fullGroups': snap.get('groups'), 'linkIds': snap.get('linkIds'), 'linksCount': len(snap.get('linkIds') or []), 'dialogs': snap.get('dialogs')}

def sample_once(pw, ver, dist, url, be, bid, spec, ds, rep, warm, out, vp, shots_dir=None):
    page = bp = None; rec = {'version': ver, 'scenario': spec['name'], 'round': rep, 'warmup': warm, 'startedAt': CL.now_iso()}
    try:
        wv_req = spec['view']; seeded = be.reset_board(ds, bid, wv_req); rec['seed'] = {'counts': seeded['digest']['counts'], 'sameSemantic': seeded.get('sameSemantic')}
        t0 = time.perf_counter(); bp = CL.open_closeout_sample(pw, dist, url, be.token, be.port, bid, wv_req, viewport=vp); rec['openMs'] = round((time.perf_counter() - t0) * 1000, 3); rec['reroutedFrontendPortRequests'] = len(getattr(bp, 'rerouted', []))
        page = bp.page
        # nav timing boundaries (from real navigation), no artificial sleep excluded from timed metrics; openMs includes readiness polling like historical runs
        try: rec['navigationTiming'] = page.evaluate("()=>{const n=performance.getEntriesByType('navigation')[0]; const p=performance.getEntriesByType('paint'); return n?{domInteractive:n.domInteractive,domContentLoaded:n.domContentLoadedEventEnd,loadEventEnd:n.loadEventEnd,duration:n.duration,type:n.type}:null;}")
        except Exception: rec['navigationTiming'] = None
        wv = CL.board_view(page)
        if spec.get('setupViewAll'):
            rec['setupViewAll'] = measure_viewall_v(bp, ds); page.wait_for_timeout(250); wv = CL.board_view(page)
        pre = observe_accounting(page, bp, ds); rec['pre'] = pre
        if not pre.get('ok'): raise RuntimeError('pre observation not ok')
        if shots_dir and rep in (0, -1):
            rec['preScreenshot'] = bp.screenshot(Path(shots_dir) / ('%s-%s-r%02d-pre.png' % (ver, spec['name'], rep)))
        exp = pre['accounting']['expectedVisibleIds']; rec['expectedVisible'] = len(exp); rec['preWv'] = wv
        rec['timings'] = {}
        for act in spec['actions']:
            try:
                if act == 'dragCard':
                    tgt = find_drag_target(page, ds, CL.board_view(page))
                    if not tgt: rec['timings'][act] = {'kind': act, 'valid': False, 'error': 'no safe drag target for rendered mode'}; break
                    rec['timings'][act] = measure_drag_backend(bp, be, bid, ds, CL.board_view(page), tgt)
                elif act == 'pan': rec['timings'][act] = measure_pan_v(bp)
                elif act == 'zoom': rec['timings'][act] = measure_zoom_v(bp)
                elif act == 'viewAll': rec['timings'][act] = measure_viewall_v(bp, ds)
            except Exception as ex: rec['timings'][act] = {'kind': act, 'valid': False, 'error': str(ex)[:300]}
            page.wait_for_timeout(250)
        post = observe_accounting(page, bp, ds); rec['post'] = post
        if not post.get('ok'): raise RuntimeError('post observation not ok')
        if shots_dir and rep in (0, -1): rec['postScreenshot'] = bp.screenshot(Path(shots_dir) / ('%s-%s-r%02d-post.png' % (ver, spec['name'], rep)))
        pa = pre['accounting']; qa = post['accounting']; av = {k: v.get('valid') for k, v in rec['timings'].items()}
        rec['actionValidity'] = av; rec['allActionsValid'] = bool(av) and all(av.values())
        rec['pageErrors'] = list(bp.page_errors); rec['externalRequests'] = list(bp.external); rec['consoleErrors'] = list(bp.console[-10:])
        rec['valid'] = bool(pre.get('ok') and post.get('ok') and pa.get('coverageComplete') and not pa.get('missing') and pa.get('duplicateCount') == 0 and pa.get('disjoint') and qa.get('coverageComplete') and not qa.get('missing') and qa.get('duplicateCount') == 0 and not rec['pageErrors'] and not rec['externalRequests'] and rec['allActionsValid'])
        rec['invalidReasons'] = [k for k, ok in [('preCoverage', bool(pa.get('coverageComplete') and not pa.get('missing') and pa.get('duplicateCount') == 0 and pa.get('disjoint'))), ('postCoverage', bool(qa.get('coverageComplete') and not qa.get('missing') and qa.get('duplicateCount') == 0)), ('actions', rec['allActionsValid']), ('pageErrors', not rec['pageErrors']), ('external', not rec['externalRequests'])] if not ok]
        rec['finishedAt'] = CL.now_iso()
    except Exception as ex:
        rec['valid'] = False; rec['error'] = str(ex)[:500]; rec['trace'] = traceback.format_exc()[-1600:]; rec['finishedAt'] = CL.now_iso()
    finally:
        try:
            if bp: bp.close()
        except Exception: pass
    return rec

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--matrix', default='fixedvisible', choices=['fixedvisible', 'density', 'mixed', 'all']); ap.add_argument('--versions', default='B,T'); ap.add_argument('--rounds', type=int, default=10); ap.add_argument('--warmup', type=int, default=1); ap.add_argument('--viewport', default='1656x1026'); ap.add_argument('--out', type=Path, required=True); ap.add_argument('--only', default=''); ap.add_argument('--dist-b', type=Path); ap.add_argument('--dist-t', type=Path); ap.add_argument('--dist-s', type=Path); ap.add_argument('--backend-src', type=Path, default=CL.BACKEND_SRC); ap.add_argument('--clear-runtime', action='store_true'); ap.add_argument('--max-attempt-factor', type=int, default=4); ap.add_argument('--time-budget-min', type=int, default=0); ap.add_argument('--port', type=int, default=int(os.environ.get('QIO_F_BACKEND_PORT', '8746'))); ap.add_argument('--wait-port-sec', type=float, default=0.0); a = ap.parse_args()
    ok_port, waited = CL.wait_port_free(a.port, timeout_s=a.wait_port_sec)
    if not ok_port:
        raise SystemExit('BUSY: isolated backend port %s already in use after %.1fs wait; refusing to collide. Stop other browser runs or change --port.' % (a.port, waited))
    versions = [v.strip() for v in a.versions.split(',') if v.strip()]
    if versions not in (['B', 'T'], ['S', 'T'], ['B', 'T', 'T', 'B']): raise SystemExit('expected --versions B,T (strict B->T->T->B) or S,T')
    base_cycle = ['S', 'T'] if versions == ['S', 'T'] else ['B', 'T']; cycle = ['B', 'T', 'T', 'B'] if base_cycle == ['B', 'T'] else ['S', 'T', 'T', 'S']
    dists = {}
    if a.dist_b: dists['B'] = a.dist_b
    if a.dist_s: dists['S'] = a.dist_s
    if a.dist_t: dists['T'] = a.dist_t
    try:
        vm = CL.read_json(CL.MANIFEST / 'versions.json')
    except Exception: vm = {}
    for v in base_cycle:
        if v not in dists:
            ent = (vm.get('versions', vm)).get(v) if vm else None
            if ent and (ent.get('distDir') or ent.get('dist')): dists[v] = Path(ent.get('distDir') or ent.get('dist'))
    for v in base_cycle:
        if v not in dists or not dists[v].is_dir(): raise SystemExit('missing dist dir for %s (provide --dist-b/--dist-s/--dist-t or manifest/versions.json)' % v)
        if not ((dists[v] / 'index.html').is_file()): raise SystemExit('not a dist dir: %s' % dists[v])
    CL.ensure_dir(a.out); runtime = R.EVIDENCE / 'runtime'; runtime.mkdir(parents=True, exist_ok=True); data = runtime / ('closeout-formal-%s-backend-data' % a.matrix)
    if a.clear_runtime and data.exists() and data.resolve().is_relative_to(runtime.resolve()): shutil.rmtree(data)
    be = R.Backend(data_dir=data, port=a.port); srv = R.start_fake_provider(); statics = {v: R.StaticServer(dists[v], 0) for v in base_cycle}; pw = None
    assert CL.wait_port_free(a.port, timeout_s=2.0)[0], 'port became busy before backend start'
    meta = {'kind': 'agent-f-closeout-headless-production-browser-formal', 'matrix': a.matrix, 'startedAt': CL.now_iso(), 'versions': base_cycle, 'cycle': ['B', 'T', 'T', 'B'] if ['B', 'T'] == base_cycle else ['S', 'T', 'T', 'S'] if False else cycle, 'rounds': a.rounds, 'warmup': a.warmup, 'viewport': a.viewport, 'boardViewportExpected': '1600x900 (page 1656x1026 minus frame)', 'dpr': 1, 'isTauriRelease': False, 'backendSrc': str(a.backend_src.resolve()), 'backendPy': str(R.BACKEND_PY), 'probePy': sys.executable, 'dists': {v: {'dir': str(dists[v].resolve()), 'tree': CL.tree_fingerprint(dists[v])} for v in base_cycle}, 'timingSeparatedFromObservation': True, 'codeVersion': 'phase3b_f_closeout.py + phase3b_f_closeout_formal.py', 'noProductionModified': True}
    samples = []; errors = []; save_log = a.out / 'raw.json.csv'
    def save(): CL.write_json(a.out / 'raw.json', {'meta': meta, 'samples': samples, 'errors': errors})
    t_start = time.monotonic(); deadline = t_start + a.time_budget_min * 60 if a.time_budget_min else None
    try:
        be.start(a.backend_src); be.seed_fake(srv.server_port); meta['health'] = be.health; pw = sync_playwright().start()
        first_ver = base_cycle[0]; probe_bp = CL.closeout_page(pw, dists[first_ver], statics[first_ver].url, be.token, be.port)
        try:
            B.wait_board(probe_bp.page, 30000, allow_empty=True); bid = B.wait_until(lambda: F.topic_state_id(probe_bp), timeout=12000)
            if not bid: raise RuntimeError('no topic board state request observed')
        finally: probe_bp.close()
        meta['activeBoardId'] = bid
        attachments = None
        if a.matrix in ('mixed', 'all'):
            import phase3b_f_attachments as ATT
            attachments = prepare_shared_attachments(be); meta['attachments'] = attachments; meta['attachmentAudit'] = {'countImages': len(attachments.get('images', [])), 'countFiles': len(attachments.get('files', [])), 'allUploadedThroughRealBackend': all(x.get('attachmentId') for x in attachments.get('images', []) + attachments.get('files', []))}
        specs = scenario_specs(a.matrix, attachments, a.only); meta['scenarios'] = [s['name'] for s in specs]; save()
        for spec in specs:
            ds = spec['dataset']()
            # warmups: one per version (B then T), not counted as valid
            for ver_base in base_cycle:
                for w in range(a.warmup):
                    warm_rec = sample_once(pw, ver_base, dists[ver_base], statics[ver_base].url, be, bid, spec, ds, -1 - w, True, a.out, tuple(int(x) for x in a.viewport.split('x')), None)
                    samples.append(warm_rec); save(); print('WARM', spec['name'], ver_base, warm_rec.get('valid'), warm_rec.get('openMs'), warm_rec.get('invalidReasons'), flush=True)
            counts = {v: 0 for v in base_cycle}; attempts = {v: 0 for v in base_cycle}; ci = 0; seq_valid = []
            while any(counts[v] < a.rounds for v in base_cycle):
                if deadline and time.monotonic() > deadline: meta['timeBudgetReached'] = True; break
                ver = cycle[ci % len(cycle)]; ci += 1
                if counts[ver] >= a.rounds: continue
                if attempts[ver] >= a.rounds * a.max_attempt_factor:
                    # try other version, eventually exit when all exhausted
                    if all(counts[v] >= a.rounds or attempts[v] >= a.rounds * a.max_attempt_factor for v in base_cycle): break
                    continue
                attempts[ver] += 1
                rep = attempts[ver] - 1
                rec = sample_once(pw, ver, dists[ver], statics[ver].url, be, bid, spec, ds, rep, False, a.out, tuple(int(x) for x in a.viewport.split('x')), CL.SHOTS / ('formal-' + ver))
                rec['acceptedIndex'] = counts[ver] if rec.get('valid') else None; rec['sequenceIndex'] = len([s for s in samples if s.get('sequence')]) if False else None
                if rec.get('valid'): counts[ver] += 1; seq_valid.append(ver)
                rec['validCountAfter'] = dict(counts); samples.append(rec); save()
                tim = rec.get('timings', {}); print('SAMPLE', spec['name'], ver, 'attempt', attempts[ver], 'valid', rec.get('valid'), 'counts', counts, 'openMs', rec.get('openMs'), 'drag', (tim.get('dragCard') or {}).get('eventMs'), 'pan', (tim.get('pan') or {}).get('eventMs'), 'zoom', (tim.get('zoom') or {}).get('driverWallMs'), 'viewAll', (tim.get('viewAll') or {}).get('driverWallMs'), 'exp', rec.get('expectedVisible'), 'full', rec.get('pre', {}).get('accounting', {}).get('fullMounted'), 'lite', rec.get('pre', {}).get('accounting', {}).get('lightweightPainted'), 'inv', rec.get('invalidReasons'), flush=True)
                if deadline and time.monotonic() > deadline: break
            meta.setdefault('acceptedSequence', {})[spec['name']] = seq_valid
            meta.setdefault('status', {})[spec['name']] = {v: {'accepted': counts[v], 'attempts': attempts[v], 'target': a.rounds} for v in base_cycle}; save()
        meta['finishedAt'] = CL.now_iso(); meta['elapsedSec'] = round(time.monotonic() - t_start, 2)
    except Exception as ex:
        errors.append({'fatal': str(ex)[:700], 'trace': traceback.format_exc()[-1800:]}); meta['fatal'] = str(ex)[:700]
    finally:
        try:
            if pw: pw.stop()
            for s in statics.values(): s.stop()
            srv.shutdown(); be.stop()
        except Exception: pass
        save()
    print('DONE', len(samples), 'errors', len(errors), 'out', str(a.out), flush=True)

def prepare_shared_attachments(be):
    """Upload deterministic synthetic fixtures from shared local closeout dir; no network/real data."""
    import urllib.parse
    fx = CL.SHARED / 'fixtures'; specs = {'images': [('tiny', 'tiny.png'), ('square', 'square.png'), ('wide', 'wide.png'), ('tall', 'tall.png'), ('large_photo', 'large_photo.png')], 'files': [('pdf', 'sample.pdf'), ('txt', 'notes.txt')]}
    out = {'images': [], 'files': []}; upload_log = []
    for group in ('images', 'files'):
        # upload each only once; keep order stable
        for key, name in specs[group]:
            raw = (fx / name).read_bytes(); headers = {'X-QIO-Name': urllib.parse.quote(name), 'X-QIO-Source-Kind': 'browser_upload', 'Authorization': 'Bearer ' + be.token, 'Content-Type': 'application/octet-stream'}
            req = __import__('urllib.request', fromlist=['Request']).Request('http://127.0.0.1:%d/api/attachments/upload' % be.port, data=raw, headers=headers, method='POST')
            with __import__('urllib.request', fromlist=['urlopen']).urlopen(req, timeout=60) as r: res = __import__('json').loads(r.read() or b'{}')
            att = res.get('attachment') or res.get('att') or res; out[group].append({'key': key, 'name': name, 'attachmentId': att.get('id'), 'version': att.get('version') or 1, 'size': len(raw), 'ok': bool(att.get('id'))}); upload_log.append({'key': key, 'id': att.get('id'), 'keys': sorted(att.keys())})
    return out

if __name__ == '__main__': main()
