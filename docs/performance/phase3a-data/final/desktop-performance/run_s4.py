# -*- coding: utf-8 -*-
"""Agent-B S4 zoom attribution: D3 500/100/200, B/S/T, 3 preconditions, >=12 valid samples/version/condition."""
import argparse, sys, os, json, time, traceback, datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
import qio_datasets as DS
import qio_formal as F
sys.path.insert(0, r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/runtime')
from performance_lock import PerformanceLock
ap = argparse.ArgumentParser()
ap.add_argument('--conditions', default='fresh,after_drag_pan,after_drag_pan_saved')
ap.add_argument('--versions', default='B,S,T')
ap.add_argument('--blocks', type=int, default=6)
ap.add_argument('--warmup', type=int, default=1)
ap.add_argument('--out', default=str(H.PERF / 's4-BST.json'))
ap.add_argument('--max-attempts', type=int, default=3)
ap.add_argument('--dry', action='store_true')
a = ap.parse_args(); OUT = Path(a.out); OUT.parent.mkdir(parents=True, exist_ok=True)
FORMAL = H.DESKTOP / 'formal'; FORMAL.mkdir(parents=True, exist_ok=True)
data = {'meta': {'schemaVersion': 1, 'agent': 'Agent-B', 'mode': 's4_zoom', 'startedAt': F.now_iso(), 'conditions': a.conditions.split(','), 'versions': a.versions.split(','), 'blocks': a.blocks, 'warmup': a.warmup, 'order': 'warmup B,S,T; blocks B,S,T,T,S,B', 'dry': a.dry, 'dataset': 'D3 500 cards / 100 groups / 200 links', 'window': {'innerWidth': 1200, 'innerHeight': 800, 'dpr': 2}, 'trajectory': {'dragCard': {'dx': -60, 'dy': -40, 'steps': 10, 'stepMs': 16, 'settleMs': 100}, 'pan': {'dx': 90, 'dy': 55, 'steps': 3, 'stepMs': 16, 'settleMs': 0}, 'zoom': {'wheels': [-120, -120, -120, 120, 120, 120], 'spacingMs': 30}}, 'timingDefinitions': {'zoom.ms': 'rAF timeline span from startFrames before first wheel to endFrames after last wheel + 2 rAF', 'zoom.driverWallMs': 'wall clock from before first wheel to after endFrames', 'firstWheelToStyleMutationMs': 'first wheel event to MutationObserver style attribute mutation on .board-surface', 'firstWheelToRafChangedMs': 'first wheel event to first rAF where computed transform changed', 'metricsDelta': 'CDP Performance.getMetrics delta before zoom to after endFrames; LayoutDuration/RecalcStyleDuration/ScriptDuration/TaskDuration in seconds', 'gc': 'CDP Performance.getMetrics GCEvents if exposed; Runtime.getHeapUsage before/after; no forced GC during measurement', 'autosave': 'window.fetch wrapper counts PUT /api/interactive/boards/*/state issued/completed/pending; condition 2 does not wait for save before zoom; condition 3 waits pending=0 before zoom'}}, 'datasets': {}, 'samples': [], 'warmups': [], 'invalidAttempts': [], 'errors': []}
def save(): OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): print(msg, json.dumps(kw, ensure_ascii=False)[:700], flush=True)
save()
port_counter = [0]
def next_port(): port_counter[0] += 1; return 9700 + (port_counter[0] % 250)
def run_sample(version, cond, ds, bid, warmup, block, order_index, expected_digest, fake):
    s = F.Session(version, FORMAL / ('data-' + version), FORMAL / ('webview-' + version), next_port(), fake)
    r = {'version': version, 'condition': cond, 'dataset': ds['name'], 'warmup': bool(warmup), 'block': block, 'orderIndex': order_index, 'startedAt': F.now_iso(), 'valid': False, 'errors': []}
    try:
        s.start(); reset = s.reset_board(ds, bid, expected_digest); s.board_id = bid
        r['reset'] = {'putMs': reset['putMs'], 'seqBefore': reset['seqBefore'], 'seqAfter': reset['seqAfter'], 'digest': reset['digest']}
        s.set_view(bid, ds['view']); r['mount'] = s.enter_interactive(ds); s.install_saves()
        r['resourcesStart'] = F.snapshot_processes(s.proc.pid)
        r['preIdle'] = {'saves': s.saves(), 'visibility': s.page.evaluate('()=>document.visibilityState'), 'hasFocus': s.page.evaluate('()=>document.hasFocus()')}
        pre = {}
        if cond == 'fresh':
            s.page.wait_for_timeout(100)
        elif cond == 'after_drag_pan':
            pre['dragCard'] = s.measure_drag_card(ds, wait_save=False)
            pre['pan'] = s.measure_pan(ds, steps=3, settle_ms=0)
        elif cond == 'after_drag_pan_saved':
            pre['dragCard'] = s.measure_drag_card(ds, wait_save=True)
            pre['pan'] = s.measure_pan(ds, steps=3, settle_ms=0)
            pre['saveWaitBeforeZoom'] = s.wait_save_idle(timeout=10000, require_issued=True, since=pre['dragCard'].get('tUp'))
        else: raise ValueError('unknown condition ' + cond)
        r['precondition'] = pre
        r['beforeZoom'] = {'saves': s.saves(), 'visibility': s.page.evaluate('()=>document.visibilityState'), 'hasFocus': s.page.evaluate('()=>document.hasFocus()')}
        r['zoom'] = s.measure_zoom(ds)
        r['afterZoom'] = {'saves': s.saves()}
        if cond == 'after_drag_pan':
            r['saveWaitAfterZoom'] = s.wait_save_idle(timeout=10000, require_issued=True, since=pre['dragCard'].get('tUp'))
        r['resourcesEnd'] = F.snapshot_processes(s.proc.pid); r['pageErrors'] = list(s.page_errors)
        checks = [r['mount'].get('counts') == ds['expected'], r['mount'].get('toolbarVisible'), r['zoom'].get('valid')]
        if cond in ('after_drag_pan', 'after_drag_pan_saved'): checks += [pre['dragCard'].get('valid'), pre['pan'].get('valid')]
        r['valid'] = bool(all(checks) and not r['pageErrors'])
        if not r['valid']: r['errors'].append('checks failed: ' + json.dumps({'mount': r['mount'].get('counts'), 'zoom': r['zoom'].get('valid'), 'pre': {k: (pre[k].get('valid') if isinstance(pre[k], dict) else None) for k in pre}, 'pageErrors': r['pageErrors']}, ensure_ascii=False))
    except Exception as ex:
        r['errors'].append(traceback.format_exc()[-2500:]); log('SAMPLE_ERROR', version=version, condition=cond, error=str(ex)[:300])
    finally:
        try: s.stop()
        except Exception as ex: r['errors'].append('stop: ' + str(ex)[:200])
        r['finishedAt'] = F.now_iso(); r['durationMs'] = round((datetime.datetime.fromisoformat(r['finishedAt']) - datetime.datetime.fromisoformat(r['startedAt'])).total_seconds() * 1000, 1)
    return r
def run_until_valid(version, cond, ds, bid, warmup, block, order_index, expected_digest, fake, max_attempts):
    attempts = []
    for attempt in range(1, max_attempts + 1):
        r = run_sample(version, cond, ds, bid, warmup, block, order_index, expected_digest, fake); r['attempt'] = attempt; attempts.append(r)
        z = r.get('zoom', {}) or {}
        log('SAMPLE', version=version, condition=cond, warmup=warmup, block=block, attempt=attempt, valid=r['valid'], durationMs=r.get('durationMs'), mount=r.get('mount', {}).get('mountStableMs'), zoomMs=z.get('ms'), firstRaf=z.get('firstWheelToRafChangedMs'), maxGap=z.get('maxFrameGapMs'), pendingStart=z.get('pendingAtStart'), savesDuring=z.get('savesDuringZoom'))
        if r['valid']: return r, attempts
        log('INVALID', version=version, condition=cond, attempt=attempt, errors=r.get('errors'))
    return attempts[-1], attempts
lock = PerformanceLock(owner='Agent-B', task='windows-desktop-performance'); fake = None
try:
    log('acquiring_lock'); lock.acquire(timeout_s=7200); data['meta']['lock'] = {'acquiredAt': lock.acquired_at, 'token': lock.token}; log('lock_acquired', at=lock.acquired_at); save()
    fake = H.start_fake_provider(8734); versions = a.versions.split(','); conditions = a.conditions.split(','); ds = DS.build_dataset('D3')
    board_ids = {}
    for v in versions:
        bid = F.prepare_board_id(v, FORMAL / ('data-' + v), FORMAL / ('webview-' + v), next_port(), fake); board_ids[v] = bid; log('board_id', version=v, boardId=bid); save()
    data['meta']['boardIds'] = board_ids; data['datasets']['D3'] = {'expected': ds['expected'], 'view': ds['view'], 'digests': {}, 'seedMs': {}}
    expected = {}
    for cond in conditions:
        for v in versions:
            for wi in range(a.warmup):
                r, attempts = run_until_valid(v, cond, ds, board_ids[v], True, wi, len(data['warmups']), expected.get(v), fake, 2); data['warmups'].append(r); data['invalidAttempts'].extend([x for x in attempts if not x['valid']]); save()
                if r.get('reset', {}).get('digest'): expected[v] = r['reset']['digest']['semanticSha256']; data['datasets']['D3']['digests'][v] = r['reset']['digest']; data['datasets']['D3']['seedMs'][v] = r['reset']['putMs']
        digs = {v: data['datasets']['D3']['digests'].get(v, {}).get('semanticSha256') for v in versions}
        if len(set(digs.values())) != 1: raise RuntimeError('dataset digest mismatch across versions: ' + str(digs))
        log('DIGEST_OK', condition=cond, sha=digs[versions[0]])
        if a.dry:
            for v in versions:
                r, attempts = run_until_valid(v, cond, ds, board_ids[v], False, 0, len(data['samples']), expected.get(v), fake, 2); data['samples'].append(r); data['invalidAttempts'].extend([x for x in attempts if not x['valid']]); save()
            continue
        for block in range(a.blocks):
            order = [versions[0], versions[1], versions[2], versions[2], versions[1], versions[0]] if len(versions) == 3 else versions
            for v in order:
                r, attempts = run_until_valid(v, cond, ds, board_ids[v], False, block, len(data['samples']), expected.get(v), fake, a.max_attempts); data['samples'].append(r); data['invalidAttempts'].extend([x for x in attempts if not x['valid']]); save()
    data['meta']['ok'] = True; save()
except Exception as ex:
    data['errors'].append(traceback.format_exc()[-4000:]); print('RUN_ERROR', data['errors'][-1], flush=True); save()
finally:
    try:
        if fake is not None: fake.shutdown(); fake.server_close()
    except Exception: pass
    try:
        lock.release(); data['meta']['lock']['releasedAt'] = F.now_iso(); log('lock_released')
    except Exception as ex: print('lock release err', ex)
    data['meta']['finishedAt'] = F.now_iso(); save()
print('S4_DONE' if data['meta'].get('ok') else 'S4_FAILED')