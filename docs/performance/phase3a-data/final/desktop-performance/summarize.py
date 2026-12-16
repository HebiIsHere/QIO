# -*- coding: utf-8 -*-
"""Agent-B summary: recompute all statistics from raw JSON samples."""
import json, statistics, math, datetime, sys
from pathlib import Path
PERF = Path(r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B/raw/performance')
OUT = PERF / 'summary.json'
def load(name):
    p = PERF / name
    if not p.exists(): return None
    try: return json.loads(p.read_text(encoding='utf-8'))
    except Exception as ex: return {'_loadError': str(ex)}
def stats(vals):
    vals = [float(v) for v in vals if isinstance(v, (int, float)) and not (isinstance(v, float) and math.isnan(v))]
    if not vals: return None
    s = sorted(vals); n = len(s)
    def pct(p):
        if n == 1: return s[0]
        k = (n - 1) * p; f = int(k); c = min(f + 1, n - 1); return s[f] + (s[c] - s[f]) * (k - f)
    return {'n': n, 'median': round(statistics.median(s), 3), 'min': round(s[0], 3), 'max': round(s[-1], 3), 'p25': round(pct(0.25), 3), 'p75': round(pct(0.75), 3), 'p95': round(pct(0.95), 3), 'mean': round(sum(s)/n, 3), 'stdev': round(statistics.stdev(s), 3) if n > 1 else 0.0}
def imp(b, t):
    if b is None or t is None or b == 0: return None
    return round((b - t) / b * 100, 2)
def get_path(obj, path):
    cur = obj
    for k in path.split('.'):
        if not isinstance(cur, dict): return None
        cur = cur.get(k)
    return cur
def sample_cpu(s):
    try:
        rs = s.get('resourcesStart', {}).get('categories', {}); re = s.get('resourcesEnd', {}).get('categories', {})
        dur = (s.get('durationMs') or 0) / 1000.0
        if dur <= 0: return None
        out = {}
        for k in sorted(set(rs) | set(re)):
            a = rs.get(k, {}); b = re.get(k, {})
            da = (a.get('cpu_user', 0) + a.get('cpu_system', 0)); db = (b.get('cpu_user', 0) + b.get('cpu_system', 0))
            out[k] = round((db - da) / dur * 100, 2)
        return {'byCategory': out, 'total': round(sum(out.values()), 2)}
    except Exception: return None
def mem_cats(s, which):
    cats = (s.get(which) or {}).get('categories', {})
    return {k: {'count': v.get('count'), 'rss': v.get('rss'), 'private': v.get('private')} for k, v in cats.items()}
def collect(rows, path):
    out = []
    for r in rows:
        v = get_path(r, path)
        if isinstance(v, (int, float)): out.append(v)
    return out
def metric_block(rows, paths):
    return {name: stats(collect(rows, path)) for name, path in paths.items()}
summary = {'generatedAt': datetime.datetime.now().astimezone().isoformat(timespec='seconds'), 'agent': 'Agent-B', 'rawDir': str(PERF), 'files': {}, 'matrix': {}, 's1s5': {}, 's4': {}, 'resources': {}, 'visual': {}}

# ---------- matrix ----------
m = load('matrix-BT-D1.json') or {}; m2 = load('matrix-BT-D2.json') or {}; m3 = load('matrix-BT-D3.json') or {}; m0 = load('matrix-BT-D0.json') or {}
matrix_files = {'D0': 'matrix-BT-D0.json', 'D1': 'matrix-BT-D1.json', 'D2': 'matrix-BT-D2.json', 'D3': 'matrix-BT-D3.json'}
matrix_all = []
for dname, fn in matrix_files.items():
    d = load(fn)
    if not d or d.get('_loadError'): continue
    summary['files'][fn] = {'ok': d.get('meta', {}).get('ok'), 'samples': len(d.get('samples', [])), 'warmups': len(d.get('warmups', [])), 'invalidAttempts': len(d.get('invalidAttempts', [])), 'errors': d.get('errors', [])[:2]}
    matrix_all.extend([{**s, '_file': fn} for s in d.get('samples', [])])
matrix_rows = []
for dname in ['D0', 'D1', 'D2', 'D3']:
    for action in ['dragCard', 'dragGroup', 'pan', 'zoom', 'backToConversation', 'enterSettings', 'backFromSettings']:
        row = {'dataset': dname, 'action': action, 'versions': {}}
        for v in ['B', 'T']:
            rows = [s for s in matrix_all if s.get('dataset') == dname and s.get('version') == v and s.get('valid') and not s.get('warmup')]
            if action in ('dragCard', 'dragGroup'):
                rows = [s for s in rows if (s.get('actions', {}).get(action) or {}).get('applicable', True) is not False]
            vals = [get_path(s, 'actions.' + action + '.ms') for s in rows]
            vals = [x for x in vals if isinstance(x, (int, float))]
            if not vals: row['versions'][v] = {'n': 0, 'applicable': False}; continue
            block = {'n': len(vals), 'ms': stats(vals)}
            if action in ('dragCard', 'dragGroup', 'pan', 'zoom'):
                block.update(metric_block(rows, {'firstResponseMs': 'actions.' + action + '.firstResponseMs', 'maxFrameGapMs': 'actions.' + action + '.maxFrameGapMs', 'over33': 'actions.' + action + '.over33', 'over50': 'actions.' + action + '.over50', 'driverWallMs': 'actions.' + action + '.driverWallMs', 'cpuPercentTotal': 'actions.' + action + '.cpuPercentTotal', 'layoutMs': 'actions.' + action + '.metricsDelta.LayoutDuration', 'recalcStyleMs': 'actions.' + action + '.metricsDelta.RecalcStyleDuration', 'scriptMs': 'actions.' + action + '.metricsDelta.ScriptDuration', 'taskMs': 'actions.' + action + '.metricsDelta.TaskDuration'}))
                # convert seconds to ms for layout/style/script/task
                for k in ['layoutMs', 'recalcStyleMs', 'scriptMs', 'taskMs']:
                    if block.get(k): block[k] = {kk: (round(vv * 1000, 3) if isinstance(vv, (int, float)) else vv) for kk, vv in block[k].items()}
                block['longTasksTotal'] = sum(len(get_path(s, 'actions.' + action + '.longTasks') or []) for s in rows)
                if action == 'zoom':
                    block.update(metric_block(rows, {'firstWheelToStyleMutationMs': 'actions.zoom.firstWheelToStyleMutationMs', 'firstWheelToRafChangedMs': 'actions.zoom.firstWheelToRafChangedMs', 'framesAfterFirst': 'actions.zoom.framesAfterFirst', 'scaleBefore': 'actions.zoom.scaleBefore', 'scaleAfter': 'actions.zoom.scaleAfter', 'minScale': 'actions.zoom.minScale', 'maxScale': 'actions.zoom.maxScale'}))
                if action in ('dragCard', 'dragGroup'):
                    block['saveWaitMs'] = stats([get_path(s, 'actions.' + action + '.saveWait.waitedMs') for s in rows])
                block['sampleCpuPercentTotal'] = stats([(sample_cpu(s) or {}).get('total') for s in rows])
                block['sampleCpuPercentByCategory'] = {k: stats([((sample_cpu(s) or {}).get('byCategory') or {}).get(k) for s in rows]) for k in ['qio_main', 'webview2', 'backend', 'other']}
                block['resourcesStart'] = {k: stats([(mem_cats(s, 'resourcesStart').get(k) or {}).get('rss') for s in rows]) for k in ['qio_main', 'webview2', 'backend']}
                block['resourcesEnd'] = {k: stats([(mem_cats(s, 'resourcesEnd').get(k) or {}).get('rss') for s in rows]) for k in ['qio_main', 'webview2', 'backend']}
                block['resourcesStartPrivate'] = {k: stats([(mem_cats(s, 'resourcesStart').get(k) or {}).get('private') for s in rows]) for k in ['qio_main', 'webview2', 'backend']}
                block['resourcesEndPrivate'] = {k: stats([(mem_cats(s, 'resourcesEnd').get(k) or {}).get('private') for s in rows]) for k in ['qio_main', 'webview2', 'backend']}
                block['resourcesStartCount'] = {k: stats([(mem_cats(s, 'resourcesStart').get(k) or {}).get('count') for s in rows]) for k in ['qio_main', 'webview2', 'backend']}
                block['resourcesEndCount'] = {k: stats([(mem_cats(s, 'resourcesEnd').get(k) or {}).get('count') for s in rows]) for k in ['qio_main', 'webview2', 'backend']}
            elif action in ('backToConversation', 'enterSettings', 'backFromSettings'):
                block['driverMs'] = stats([get_path(s, 'actions.' + action + '.driverMs') for s in rows])
            row['versions'][v] = block
        b = row['versions'].get('B', {}).get('ms', {}).get('median') if row['versions'].get('B', {}).get('ms') else None
        t = row['versions'].get('T', {}).get('ms', {}).get('median') if row['versions'].get('T', {}).get('ms') else None
        row['improvementPct_B_to_T'] = imp(b, t)
        row['note'] = 'positive improvement = T lower/faster than B'
        matrix_rows.append(row)
summary['matrix'] = {'rows': matrix_rows, 'mount': []}
for dname in ['D0', 'D1', 'D2', 'D3']:
    row = {'dataset': dname, 'versions': {}}
    for v in ['B', 'T']:
        rows = [s for s in matrix_all if s.get('dataset') == dname and s.get('version') == v and s.get('valid') and not s.get('warmup')]
        if not rows: row['versions'][v] = {'n': 0}; continue
        row['versions'][v] = {'n': len(rows), **metric_block(rows, {'enterInteractiveMs': 'mount.enterInteractiveMs', 'mountStableMs': 'mount.mountStableMs', 'mountTotalMs': 'mount.mountTotalMs', 'driverMs': 'mount.driverMs'})}
    b = row['versions'].get('B', {}).get('mountStableMs', {}).get('median') if row['versions'].get('B', {}).get('mountStableMs') else None
    t = row['versions'].get('T', {}).get('mountStableMs', {}).get('median') if row['versions'].get('T', {}).get('mountStableMs') else None
    row['improvementPct_B_to_T_mountStable'] = imp(b, t); summary['matrix']['mount'].append(row)

# ---------- s1s5 ----------
s = load('s1s5-BS.json')
if s and not s.get('_loadError'):
    summary['files']['s1s5-BS.json'] = {'ok': s.get('meta', {}).get('ok'), 'samples': len(s.get('samples', [])), 'warmups': len(s.get('warmups', [])), 'invalidAttempts': len(s.get('invalidAttempts', [])), 'errors': s.get('errors', [])[:2]}
    rows_out = []
    for sc, actions in [('S1', ['dragCard']), ('S5', ['pan', 'zoom'])]:
        for action in actions:
            row = {'scenario': sc, 'action': action, 'versions': {}}
            for v in ['B', 'S']:
                rows = [x for x in s.get('samples', []) if x.get('scenario') == sc and x.get('version') == v and x.get('valid') and not x.get('warmup')]
                vals = [get_path(x, 'actions.' + action + '.ms') for x in rows]; vals = [x for x in vals if isinstance(x, (int, float))]
                if not vals: row['versions'][v] = {'n': 0}; continue
                block = {'n': len(vals), 'ms': stats(vals)}
                block.update(metric_block(rows, {'firstResponseMs': 'actions.' + action + '.firstResponseMs', 'maxFrameGapMs': 'actions.' + action + '.maxFrameGapMs', 'over33': 'actions.' + action + '.over33', 'over50': 'actions.' + action + '.over50', 'driverWallMs': 'actions.' + action + '.driverWallMs', 'cpuPercentTotal': 'actions.' + action + '.cpuPercentTotal', 'layoutMs': 'actions.' + action + '.metricsDelta.LayoutDuration', 'recalcStyleMs': 'actions.' + action + '.metricsDelta.RecalcStyleDuration', 'scriptMs': 'actions.' + action + '.metricsDelta.ScriptDuration', 'taskMs': 'actions.' + action + '.metricsDelta.TaskDuration'}))
                for k in ['layoutMs', 'recalcStyleMs', 'scriptMs', 'taskMs']:
                    if block.get(k): block[k] = {kk: (round(vv * 1000, 3) if isinstance(vv, (int, float)) else vv) for kk, vv in block[k].items()}
                block['longTasksTotal'] = sum(len(get_path(x, 'actions.' + action + '.longTasks') or []) for x in rows)
                block['saveWaitMs'] = stats([get_path(x, 'actions.' + action + '.saveWait.waitedMs') for x in rows])
                block['pendingAtStart'] = [get_path(x, 'actions.' + action + '.pendingAtStart') for x in rows]
                block['savesDuringZoom'] = [get_path(x, 'actions.' + action + '.savesDuringZoom') for x in rows] if action == 'zoom' else None
                block['preIdlePending'] = [get_path(x, 'preIdle.saves.pending') for x in rows]
                block['preIdleVisibility'] = sorted(set(str(get_path(x, 'preIdle.visibility')) for x in rows))
                block['preIdleHasFocus'] = [get_path(x, 'preIdle.hasFocus') for x in rows]
                # outliers > median + 3*MAD or > 2*median
                med = statistics.median(vals); mad = statistics.median([abs(x - med) for x in vals]) if vals else 0
                block['outliers'] = [{'orderIndex': x.get('orderIndex'), 'block': x.get('block'), 'ms': get_path(x, 'actions.' + action + '.ms'), 'maxFrameGapMs': get_path(x, 'actions.' + action + '.maxFrameGapMs'), 'longTasks': len(get_path(x, 'actions.' + action + '.longTasks') or [])} for x in rows if (get_path(x, 'actions.' + action + '.ms') or 0) > med + 3 * max(mad, 1e-9) or (get_path(x, 'actions.' + action + '.ms') or 0) > 2 * med]
                row['versions'][v] = block
            b = row['versions'].get('B', {}).get('ms', {}).get('median') if row['versions'].get('B', {}).get('ms') else None
            sv = row['versions'].get('S', {}).get('ms', {}).get('median') if row['versions'].get('S', {}).get('ms') else None
            row['improvementPct_B_to_S'] = imp(b, sv); row['note'] = 'positive improvement = S lower/faster than B'
            rows_out.append(row)
    summary['s1s5'] = {'rows': rows_out, 'historicalAnomaliesMs': {'S1_dragCard': {'B': 312, 'S': 825}, 'S5_pan': {'B': 1425, 'S': 3915}, 'S5_zoom': {'B': 1275, 'S': 3664}}, 'historicalNote': 'historical anomaly numbers from TASK-B; historical closeout matrix-ST-S1S5.json is browser component harness B vs T, not Tauri desktop; new B/S data are real Tauri Release WebView2.'}

# ---------- s4 ----------
s4_files = sorted([p.name for p in PERF.glob('s4-BST-*.json') if 'aborted' not in p.name])
if (PERF / 's4-BST.json').exists(): s4_files.append('s4-BST.json')
z = None
if s4_files:
    z = {'meta': {'ok': True}, 'samples': [], 'warmups': [], 'invalidAttempts': [], 'errors': []}
    for fn in s4_files:
        d = load(fn)
        if not d or d.get('_loadError'): continue
        summary['files'][fn] = {'ok': d.get('meta', {}).get('ok'), 'samples': len(d.get('samples', [])), 'warmups': len(d.get('warmups', [])), 'invalidAttempts': len(d.get('invalidAttempts', [])), 'errors': d.get('errors', [])[:2]}
        z['samples'].extend(d.get('samples', [])); z['warmups'].extend(d.get('warmups', [])); z['invalidAttempts'].extend(d.get('invalidAttempts', [])); z['errors'].extend(d.get('errors', [])); z['meta']['ok'] = z['meta']['ok'] and bool(d.get('meta', {}).get('ok'))
if z and not z.get('_loadError'):
    rows_out = []
    for cond in ['fresh', 'after_drag_pan', 'after_drag_pan_saved']:
        row = {'condition': cond, 'versions': {}}
        for v in ['B', 'S', 'T']:
            rows = [x for x in z.get('samples', []) if x.get('condition') == cond and x.get('version') == v and x.get('valid') and not x.get('warmup')]
            vals = [get_path(x, 'zoom.ms') for x in rows]; vals = [x for x in vals if isinstance(x, (int, float))]
            if not vals: row['versions'][v] = {'n': 0}; continue
            block = {'n': len(vals), 'zoomMs': stats(vals)}
            block.update(metric_block(rows, {'driverWallMs': 'zoom.driverWallMs', 'firstWheelToStyleMutationMs': 'zoom.firstWheelToStyleMutationMs', 'firstWheelToRafChangedMs': 'zoom.firstWheelToRafChangedMs', 'maxFrameGapMs': 'zoom.maxFrameGapMs', 'over33': 'zoom.over33', 'over50': 'zoom.over50', 'framesAfterFirst': 'zoom.framesAfterFirst', 'layoutMs': 'zoom.metricsDelta.LayoutDuration', 'recalcStyleMs': 'zoom.metricsDelta.RecalcStyleDuration', 'scriptMs': 'zoom.metricsDelta.ScriptDuration', 'taskMs': 'zoom.metricsDelta.TaskDuration', 'cpuPercentTotal': 'zoom.cpuPercentTotal', 'heapDelta': 'zoom.gc.heapDelta', 'pendingAtStart': 'zoom.pendingAtStart', 'pendingAtEnd': 'zoom.pendingAtEnd', 'savesDuringZoom': 'zoom.savesDuringZoom', 'preDragMs': 'precondition.dragCard.ms', 'prePanMs': 'precondition.pan.ms', 'saveWaitBeforeZoomMs': 'precondition.saveWaitBeforeZoom.waitedMs', 'saveWaitAfterZoomMs': 'saveWaitAfterZoom.waitedMs'}))
            for k in ['layoutMs', 'recalcStyleMs', 'scriptMs', 'taskMs']:
                if block.get(k): block[k] = {kk: (round(vv * 1000, 3) if isinstance(vv, (int, float)) else vv) for kk, vv in block[k].items()}
            block['longTasksTotal'] = sum(len(get_path(x, 'zoom.longTasks') or []) for x in rows)
            block['samplesWithSavesDuringZoom'] = sum(1 for x in rows if (get_path(x, 'zoom.savesDuringZoom') or 0) > 0)
            block['samplesWithPendingAtStart'] = sum(1 for x in rows if (get_path(x, 'zoom.pendingAtStart') or 0) > 0)
            block['gcMetricExposed'] = any(get_path(x, 'zoom.metricsDelta.GCEvents') is not None for x in rows)
            block['samples'] = [{'orderIndex': x.get('orderIndex'), 'block': x.get('block'), 'zoomMs': get_path(x, 'zoom.ms'), 'firstRaf': get_path(x, 'zoom.firstWheelToRafChangedMs'), 'maxGap': get_path(x, 'zoom.maxFrameGapMs'), 'pendingStart': get_path(x, 'zoom.pendingAtStart'), 'savesDuring': get_path(x, 'zoom.savesDuringZoom')} for x in rows]
            row['versions'][v] = block
        b = row['versions'].get('B', {}).get('zoomMs', {}).get('median') if row['versions'].get('B', {}).get('zoomMs') else None
        sv = row['versions'].get('S', {}).get('zoomMs', {}).get('median') if row['versions'].get('S', {}).get('zoomMs') else None
        t = row['versions'].get('T', {}).get('zoomMs', {}).get('median') if row['versions'].get('T', {}).get('zoomMs') else None
        row['improvementPct_B_to_S'] = imp(b, sv); row['improvementPct_B_to_T'] = imp(b, t); row['improvementPct_S_to_T'] = imp(sv, t)
        row['note'] = 'positive improvement = later version lower/faster; negative = slower'
        rows_out.append(row)
    summary['s4'] = {'rows': rows_out, 'historicalReferenceMs': {'B': 737.5, 'T': 820.8, 'deltaPct_B_to_T': -11.3, 'note': 'historical browser component harness S4 zoom; not Tauri desktop; new data real Tauri Release WebView2'}}

# ---------- resources ----------
res = load('resources-BTS.json')
if res and not res.get('_loadError'):
    summary['files']['resources-BTS.json'] = {'ok': res.get('meta', {}).get('ok'), 'samples': len(res.get('samples', [])), 'errors': res.get('errors', [])[:2]}
    rows_out = []
    for smp in res.get('samples', []):
        for st in smp.get('stages', []):
            cats = st.get('categories', {})
            rows_out.append({'version': smp.get('version'), 'dataset': smp.get('dataset'), 'stage': st.get('label'), 'categories': {k: {'count': v.get('count'), 'rss': v.get('rss'), 'private': v.get('private'), 'pagefile': v.get('pagefile')} for k, v in cats.items()}, 'totalRss': st.get('totalRss'), 'totalPrivate': st.get('totalPrivate'), 'gpu': st.get('gpu'), 'cpuPercent': st.get('cpuPercent'), 'cpuPercentTotal': st.get('cpuPercentTotal'), 'systemCpuPercent': st.get('systemCpuPercent'), 'saves': st.get('saves')})
    summary['resources'] = {'rows': rows_out, 'host': res.get('meta', {}).get('host'), 'notes': res.get('meta', {}).get('notes')}

# ---------- visual ----------
vis = load('visual-BT.json')
if vis and not vis.get('_loadError'):
    summary['files']['visual-BT.json'] = {'ok': vis.get('meta', {}).get('ok'), 'errors': vis.get('errors', [])[:2]}
    vrows = []
    for smp in vis.get('samples', []):
        for dname, d in (smp.get('datasets') or {}).items():
            vrows.append({'version': smp.get('version'), 'dataset': dname, 'valid': d.get('valid'), 'errors': d.get('errors', [])[:1], 'shots': [{'name': x['name'], 'path': x['path'], 'pixel': x['pixel']} for x in d.get('shots', [])], 'geometry': {k: {'counts': v.get('counts'), 'surfaceTransform': v.get('surfaceTransform'), 'toolbar': v.get('toolbar'), 'cardToolbar': v.get('cardToolbar'), 'cardToolbarHost': v.get('cardToolbarHost'), 'linkEndpointCheck': v.get('linkEndpointCheck')} for k, v in (d.get('geometry') or {}).items()}})
    summary['visual'] = {'rows': vrows, 'comparisons': vis.get('comparisons', [])}

OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
print('SUMMARY_WRITTEN', OUT)
print('matrix rows', len(summary['matrix'].get('rows', [])), 's1s5 rows', len(summary['s1s5'].get('rows', [])), 's4 rows', len(summary['s4'].get('rows', [])), 'resource rows', len(summary['resources'].get('rows', [])), 'visual rows', len(summary['visual'].get('rows', [])))