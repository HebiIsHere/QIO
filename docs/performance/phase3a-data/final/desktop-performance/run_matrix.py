# -*- coding: utf-8 -*-
"""Agent-B formal D0-D3 Tauri Release matrix: B/T alternating B,T,T,B, >=10 valid samples/version."""
import argparse, sys, os, json, time, traceback, datetime, shutil
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
import qio_datasets as DS
import qio_formal as F
sys.path.insert(0, r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/runtime')
from performance_lock import PerformanceLock

ap = argparse.ArgumentParser()
ap.add_argument('--datasets', default='D0,D1,D2,D3')
ap.add_argument('--versions', default='B,T')
ap.add_argument('--blocks', type=int, default=5)
ap.add_argument('--warmup', type=int, default=1)
ap.add_argument('--out', default=str(H.PERF / 'matrix-BT.json'))
ap.add_argument('--max-attempts', type=int, default=3)
ap.add_argument('--dry', action='store_true', help='one non-formal sample per version/dataset for harness validation')
a = ap.parse_args()
OUT = Path(a.out); OUT.parent.mkdir(parents=True, exist_ok=True)
FORMAL = H.DESKTOP / 'formal'; FORMAL.mkdir(parents=True, exist_ok=True)

data = {'meta': {'schemaVersion': 1, 'agent': 'Agent-B', 'mode': 'matrix', 'startedAt': F.now_iso(), 'datasets': a.datasets.split(','), 'versions': a.versions.split(','), 'blocks': a.blocks, 'warmup': a.warmup, 'order': 'warmup B,T; blocks B,T,T,B', 'dry': a.dry, 'window': {'innerWidth': 1200, 'innerHeight': 800, 'dpr': 2}, 'viewport': 'Tauri Release WebView2 1200x800 DPR2', 'trajectory': {'dragCard': {'dx': -60, 'dy': -40, 'steps': 10, 'stepMs': 16}, 'dragGroup': {'dx': -60, 'dy': -40, 'steps': 10, 'stepMs': 16}, 'pan': {'dx': 90, 'dy': 55, 'steps': 8, 'stepMs': 16}, 'zoom': {'wheels': [-120, -120, -120, 120, 120, 120], 'spacingMs': 30}, 'settleMs': 100}, 'timingDefinitions': {'enterInteractiveMs': 'in-page performance.now from click on mode switch to first rAF where [data-im=board] has nonzero rect', 'mountStableMs': 'board visible to third consecutive rAF with expected card/group/link counts and visible board-toolbar', 'dragCard.ms': 'in-page pointerdown to pointerup on card', 'dragCard.firstResponseMs': 'pointerdown to first rAF where card bounding rect changed >0.5px', 'dragGroup.ms': 'in-page pointerdown on group-head to pointerup', 'pan.ms': 'in-page pointerdown on blank viewport to pointerup', 'pan.firstResponseMs': 'pointerdown to first rAF where .board-surface computed transform changed', 'zoom.ms': 'rAF timeline span from startFrames before first wheel to endFrames after last wheel + 2 rAF', 'zoom.firstWheelToRafChangedMs': 'first wheel event to first rAF where computed transform changed', 'zoom.firstWheelToStyleMutationMs': 'first wheel event to MutationObserver style attribute mutation on .board-surface', 'backToConversation.ms': 'click event to first rAF where #composer-input visible', 'enterSettings.ms': 'click event to first rAF where settings-back visible', 'backFromSettings.ms': 'click event to first rAF where #composer-input visible', 'metricsDelta': 'CDP Performance.getMetrics delta before action to after settle; LayoutDuration/RecalcStyleDuration/ScriptDuration/TaskDuration in seconds', 'cpuPercent': 'psutil process CPU time delta / action wall time * 100 by category'}}, 'datasets': {}, 'samples': [], 'warmups': [], 'invalidAttempts': [], 'errors': []}
def save(): OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): print(msg, json.dumps(kw, ensure_ascii=False)[:700], flush=True)
save()

port_counter = [0]
def next_port():
    port_counter[0] += 1; return 9400 + (port_counter[0] % 400)

def run_sample(version, ds, bid, warmup, block, order_index, expected_digest, fake_provider):
    data_dir = FORMAL / ('data-' + version); webview_dir = FORMAL / ('webview-' + version)
    s = F.Session(version, data_dir, webview_dir, next_port(), fake_provider)
    r = {'version': version, 'dataset': ds['name'], 'warmup': bool(warmup), 'block': block, 'orderIndex': order_index, 'startedAt': F.now_iso(), 'valid': False, 'errors': []}
    try:
        s.start()
        reset = s.reset_board(ds, bid, expected_digest); s.board_id = bid
        r['reset'] = {'putMs': reset['putMs'], 'seqBefore': reset['seqBefore'], 'seqAfter': reset['seqAfter'], 'digest': reset['digest']}
        s.set_view(bid, ds['view'])
        r['mount'] = s.enter_interactive(ds)
        s.install_saves()
        r['resourcesStart'] = F.snapshot_processes(s.proc.pid)
        acts = {}
        if ds['expected']['cards'] > 0:
            acts['dragCard'] = s.measure_drag_card(ds, wait_save=True)
        else:
            acts['dragCard'] = {'applicable': False, 'reason': 'D0 has 0 cards'}
        if ds['expected']['groups'] > 0:
            acts['dragGroup'] = s.measure_drag_group(ds, wait_save=True)
        else:
            acts['dragGroup'] = {'applicable': False, 'reason': 'dataset has 0 groups'}
        acts['pan'] = s.measure_pan(ds)
        acts['zoom'] = s.measure_zoom(ds)
        acts['backToConversation'] = s.back_to_conversation()
        acts['enterSettings'] = s.enter_settings()
        acts['backFromSettings'] = s.back_from_settings()
        r['actions'] = acts
        r['resourcesEnd'] = F.snapshot_processes(s.proc.pid)
        r['pageErrors'] = list(s.page_errors)
        checks = [r['mount'].get('counts') == ds['expected'], r['mount'].get('toolbarVisible'), acts['pan'].get('valid'), acts['zoom'].get('valid'), acts['backToConversation'].get('valid'), acts['enterSettings'].get('valid'), acts['backFromSettings'].get('valid')]
        if ds['expected']['cards'] > 0: checks.append(acts['dragCard'].get('valid'))
        if ds['expected']['groups'] > 0: checks.append(acts['dragGroup'].get('valid'))
        r['valid'] = bool(all(checks) and not r['pageErrors'])
        if not r['valid']: r['errors'].append('checks failed: ' + json.dumps({'mount': r['mount'].get('counts'), 'dragCard': acts['dragCard'].get('valid'), 'dragGroup': acts['dragGroup'].get('valid'), 'pan': acts['pan'].get('valid'), 'zoom': acts['zoom'].get('valid'), 'back': acts['backToConversation'].get('valid'), 'settings': acts['enterSettings'].get('valid'), 'backSettings': acts['backFromSettings'].get('valid'), 'pageErrors': r['pageErrors']}, ensure_ascii=False))
    except Exception as ex:
        r['errors'].append(traceback.format_exc()[-2500:]); log('SAMPLE_ERROR', version=version, dataset=ds['name'], error=str(ex)[:300])
    finally:
        try: s.stop()
        except Exception as ex: r['errors'].append('stop: ' + str(ex)[:200])
        r['finishedAt'] = F.now_iso(); r['durationMs'] = round((datetime.datetime.fromisoformat(r['finishedAt']) - datetime.datetime.fromisoformat(r['startedAt'])).total_seconds() * 1000, 1)
    return r

def run_until_valid(version, ds, bid, warmup, block, order_index, expected_digest, fake_provider, max_attempts):
    attempts = []
    for attempt in range(1, max_attempts + 1):
        r = run_sample(version, ds, bid, warmup, block, order_index, expected_digest, fake_provider); r['attempt'] = attempt; attempts.append(r)
        log('SAMPLE', version=version, dataset=ds['name'], warmup=warmup, block=block, attempt=attempt, valid=r['valid'], durationMs=r.get('durationMs'), mount=r.get('mount', {}).get('mountStableMs'), dragCard=(r.get('actions', {}).get('dragCard', {}) or {}).get('ms'), dragGroup=(r.get('actions', {}).get('dragGroup', {}) or {}).get('ms'), pan=(r.get('actions', {}).get('pan', {}) or {}).get('ms'), zoom=(r.get('actions', {}).get('zoom', {}) or {}).get('ms'))
        if r['valid']: return r, attempts
        log('INVALID', version=version, dataset=ds['name'], attempt=attempt, errors=r.get('errors'))
    return attempts[-1], attempts

lock = PerformanceLock(owner='Agent-B', task='windows-desktop-performance')
fake = None
try:
    log('acquiring_lock'); lock.acquire(timeout_s=7200); data['meta']['lock'] = {'acquiredAt': lock.acquired_at, 'token': lock.token}; log('lock_acquired', at=lock.acquired_at); save()
    fake = H.start_fake_provider(8734)
    versions = a.versions.split(','); datasets = a.datasets.split(',')
    # discover topic board id per version once
    board_ids = {}
    for v in versions:
        bid = F.prepare_board_id(v, FORMAL / ('data-' + v), FORMAL / ('webview-' + v), next_port(), fake); board_ids[v] = bid; log('board_id', version=v, boardId=bid); save()
    data['meta']['boardIds'] = board_ids
    for dname in datasets:
        ds = DS.build_dataset(dname); data['datasets'].setdefault(dname, {'expected': ds['expected'], 'view': ds['view'], 'digests': {}, 'seedMs': {}})
        expected = {}
        # warmup
        for v in versions:
            for wi in range(a.warmup):
                r, attempts = run_until_valid(v, ds, board_ids[v], True, wi, len(data['warmups']), expected.get(v), fake, 2)
                data['warmups'].append(r); data['invalidAttempts'].extend([x for x in attempts if not x['valid']]); save()
                if r.get('reset', {}).get('digest'):
                    expected[v] = r['reset']['digest']['semanticSha256']; data['datasets'][dname]['digests'][v] = r['reset']['digest']; data['datasets'][dname]['seedMs'][v] = r['reset']['putMs']
        # compare digests across versions
        digs = {v: data['datasets'][dname]['digests'].get(v, {}).get('semanticSha256') for v in versions}
        if len(set(digs.values())) != 1: raise RuntimeError('dataset digest mismatch across versions: ' + str(digs))
        log('DIGEST_OK', dataset=dname, sha=digs[versions[0]])
        if a.dry:
            for v in versions:
                r, attempts = run_until_valid(v, ds, board_ids[v], False, 0, len(data['samples']), expected.get(v), fake, 2)
                data['samples'].append(r); data['invalidAttempts'].extend([x for x in attempts if not x['valid']]); save()
            continue
        for block in range(a.blocks):
            order = [versions[0], versions[1], versions[1], versions[0]] if len(versions) == 2 else versions
            for v in order:
                r, attempts = run_until_valid(v, ds, board_ids[v], False, block, len(data['samples']), expected.get(v), fake, a.max_attempts)
                data['samples'].append(r); data['invalidAttempts'].extend([x for x in attempts if not x['valid']]); save()
    data['meta']['finishedAt'] = F.now_iso(); data['meta']['ok'] = True; save()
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
print('MATRIX_DONE' if data['meta'].get('ok') else 'MATRIX_FAILED')