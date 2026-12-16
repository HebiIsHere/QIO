# -*- coding: utf-8 -*-
"""Agent-B B8 Windows resource probe: real Tauri Release stages with psutil + GPU counters + CPU."""
import argparse, sys, os, json, time, traceback, datetime, platform
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import qio_desktop_harness as H
import qio_datasets as DS
import qio_formal as F
sys.path.insert(0, r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/runtime')
from performance_lock import PerformanceLock
import psutil
ap = argparse.ArgumentParser()
ap.add_argument('--datasets', default='D3,D1')
ap.add_argument('--versions', default='B,T,S')
ap.add_argument('--out', default=str(H.PERF / 'resources-BTS.json'))
ap.add_argument('--idle-seconds', type=float, default=10.0)
a = ap.parse_args(); OUT = Path(a.out); OUT.parent.mkdir(parents=True, exist_ok=True)
FORMAL = H.DESKTOP / 'formal'; FORMAL.mkdir(parents=True, exist_ok=True)
data = {'meta': {'schemaVersion': 1, 'agent': 'Agent-B', 'mode': 'resources', 'startedAt': F.now_iso(), 'datasets': a.datasets.split(','), 'versions': a.versions.split(','), 'idleSeconds': a.idle_seconds, 'stages': ['startup_stable', 'interactive_mount', 'after_drag', 'after_zoom', 'after_back_conversation', 'after_idle'], 'notes': ['Working set (rss) is not exclusive physical memory; private bytes are private commit; GPU shared memory is shared.', 'CPU percent sampled over 0.5s per stage by category; system CPU from psutil.cpu_percent.', 'GPU counters from Windows Get-Counter GPU Engine/GPU Process Memory filtered to process-tree pids.']}, 'samples': [], 'errors': []}
def save(): OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): print(msg, json.dumps(kw, ensure_ascii=False)[:700], flush=True)
save()
port_counter = [0]
def next_port(): port_counter[0] += 1; return 9800 + (port_counter[0] % 150)
def stage(s, label, gpu=True):
    r = F.collect_stage_resources(s.proc.pid, label, gpu=gpu, cpu_sample_s=0.5)
    r['saves'] = s.saves() if s.page else None
    return r
lock = PerformanceLock(owner='Agent-B', task='windows-desktop-performance'); fake = None
try:
    log('acquiring_lock'); lock.acquire(timeout_s=7200); data['meta']['lock'] = {'acquiredAt': lock.acquired_at, 'token': lock.token}; log('lock_acquired', at=lock.acquired_at); save()
    fake = H.start_fake_provider(8734); versions = a.versions.split(','); datasets = a.datasets.split(',')
    data['meta']['host'] = {'platform': platform.platform(), 'python': sys.version.split()[0], 'cpuCountLogical': psutil.cpu_count(logical=True), 'cpuCountPhysical': psutil.cpu_count(logical=False), 'memoryTotal': psutil.virtual_memory().total, 'memoryAvailable': psutil.virtual_memory().available}
    board_ids = {}
    for v in versions:
        bid = F.prepare_board_id(v, FORMAL / ('data-' + v), FORMAL / ('webview-' + v), next_port(), fake); board_ids[v] = bid; log('board_id', version=v, boardId=bid); save()
    data['meta']['boardIds'] = board_ids
    for dname in datasets:
        ds = DS.build_dataset(dname)
        for v in versions:
            s = F.Session(v, FORMAL / ('data-' + v), FORMAL / ('webview-' + v), next_port(), fake)
            r = {'version': v, 'dataset': dname, 'startedAt': F.now_iso(), 'stages': [], 'actions': {}, 'errors': [], 'valid': False}
            try:
                s.start(); r['cdpVersion'] = s.cdp_version; r['ua'] = s.page.evaluate('()=>navigator.userAgent'); r['window'] = s.page.evaluate('()=>({w:innerWidth,h:innerHeight,dpr:devicePixelRatio,outerW:outerWidth,outerH:outerHeight})')
                reset = s.reset_board(ds, board_ids[v], None); s.board_id = board_ids[v]; r['reset'] = {'putMs': reset['putMs'], 'digest': reset['digest']}
                s.set_view(board_ids[v], ds['view']); s.page.wait_for_timeout(1500)
                r['stages'].append(stage(s, 'startup_stable')); log('STAGE', version=v, dataset=dname, stage='startup_stable', cats={k: (x['count'], x['rss'], x['private']) for k, x in r['stages'][-1]['categories'].items()}, gpu=r['stages'][-1].get('gpu', {}).get('totals'))
                r['mount'] = s.enter_interactive(ds); s.install_saves(); s.page.wait_for_timeout(500)
                r['stages'].append(stage(s, 'interactive_mount')); log('STAGE', version=v, dataset=dname, stage='interactive_mount', cats={k: (x['count'], x['rss'], x['private']) for k, x in r['stages'][-1]['categories'].items()}, gpu=r['stages'][-1].get('gpu', {}).get('totals'))
                if ds['expected']['cards'] > 0:
                    r['actions']['dragCard'] = s.measure_drag_card(ds, wait_save=True); s.page.wait_for_timeout(300)
                    r['stages'].append(stage(s, 'after_drag')); log('STAGE', version=v, dataset=dname, stage='after_drag', cats={k: (x['count'], x['rss'], x['private']) for k, x in r['stages'][-1]['categories'].items()}, gpu=r['stages'][-1].get('gpu', {}).get('totals'))
                r['actions']['zoom'] = s.measure_zoom(ds); s.page.wait_for_timeout(300)
                r['stages'].append(stage(s, 'after_zoom')); log('STAGE', version=v, dataset=dname, stage='after_zoom', cats={k: (x['count'], x['rss'], x['private']) for k, x in r['stages'][-1]['categories'].items()}, gpu=r['stages'][-1].get('gpu', {}).get('totals'))
                r['actions']['backToConversation'] = s.back_to_conversation(); s.page.wait_for_timeout(500)
                r['stages'].append(stage(s, 'after_back_conversation')); log('STAGE', version=v, dataset=dname, stage='after_back_conversation', cats={k: (x['count'], x['rss'], x['private']) for k, x in r['stages'][-1]['categories'].items()}, gpu=r['stages'][-1].get('gpu', {}).get('totals'))
                s.page.wait_for_timeout(int(a.idle_seconds * 1000))
                r['stages'].append(stage(s, 'after_idle')); log('STAGE', version=v, dataset=dname, stage='after_idle', cats={k: (x['count'], x['rss'], x['private']) for k, x in r['stages'][-1]['categories'].items()}, gpu=r['stages'][-1].get('gpu', {}).get('totals'))
                r['pageErrors'] = list(s.page_errors); r['valid'] = bool(not r['pageErrors'] and all(x.get('gpu', {}).get('ok') for x in r['stages']))
            except Exception as ex:
                r['errors'].append(traceback.format_exc()[-2500:]); log('RESOURCE_ERROR', version=v, dataset=dname, error=str(ex)[:300])
            finally:
                try: s.stop()
                except Exception as ex: r['errors'].append('stop: ' + str(ex)[:200])
                r['finishedAt'] = F.now_iso(); data['samples'].append(r); save()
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
print('RESOURCES_DONE' if data['meta'].get('ok') else 'RESOURCES_FAILED')