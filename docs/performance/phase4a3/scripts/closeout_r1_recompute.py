#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 4A3 closeout: read-only recomputation of historical opening raw.

Reads the committed S0-S3 opening.json without editing them. T2/T3 are
recomputed from the same target board-state request: t0 is request issue,
tDone is the observed response body completion. The old T3 mark was the
later rAF discovery time and is NOT a request completion timestamp.
"""
from __future__ import annotations
import argparse, hashlib, json, math, statistics
from pathlib import Path
HERE = Path(__file__).resolve().parent
DOC = HERE.parent
DATA = DOC / 'data'
OUT = DATA / 'closeout' / 'r1-opening-recompute.json'
SCENARIOS = ('S0', 'S1', 'S2', 'S3')

def stats(values):
    values = [v for v in values if scalar(v)]
    if not values: return {'n': 0, 'values': [], 'median': None, 'min': None, 'max': None}
    return {'n': len(values), 'values': values, 'median': round(statistics.median(values), 3), 'min': min(values), 'max': max(values)}

def scalar(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

def sha256_file(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def verify_round(path):
    raw = json.loads(path.read_text(encoding='utf-8'))
    assert raw['schema'] == 'qio-a3-opening-probe/1' and raw['version'] == '4a3-opening-1', path
    cfg = raw['config']; marks = raw['marks']; requests = raw['requests']
    def mark(name):
        hits = [m for m in marks if m['name'] == name and m['source'] == 'auto']
        assert len(hits) == 1, (path, name, len(hits))
        return hits[0]
    t0mark = mark('T0'); oldt2 = mark('T2'); oldt3 = mark('T3'); t4mark = mark('T4')
    optional_t5 = [m for m in marks if m['name'] == 'T5' and m['source'] == 'auto']
    assert len(optional_t5) <= 1, (path, 'T5', len(optional_t5))
    t5mark = optional_t5[0] if optional_t5 else None
    if path.parent.parent.name == 'S0':
        assert t5mark is None and not [m for m in marks if m['name'] in ('T5', 'T7', 'T8')], (path, 'S0 must have no cards/T5')
    else:
        assert t5mark is not None, (path, 'non-S0 opening requires T5')
    t0 = t0mark['t']; assert scalar(t0)
    d2, d3 = oldt2['detail'], oldt3['detail']
    assert d2['requestId'] == d3['requestId'] and d2['boardId'] == d3['boardId'] == cfg['boardId'], path
    target_id = d2['requestId']
    hits = [r for r in requests if r['id'] == target_id]
    assert len(hits) == 1; req = hits[0]
    assert req['kind'] == 'board-state' and req['method'] == 'GET' and req['boardId'] == cfg['boardId'], path
    for k in ('t0', 'tDone', 'tResponse'): assert scalar(req[k]), (path, k, req[k])
    assert d2['tIssue'] == req['t0'] and d3['tIssue'] == req['t0'] and d3['tBodyDone'] == req['tDone'], (path, 'T2/T3 detail issue mismatch')
    # Historical markOnce discarded the supplied timestamp. The detail preserved
    # the real request issue, while mark.t was sampled later in the same rAF.
    assert oldt3['t'] >= req['tDone'], (path, 'T3 discovery precedes body completion')
    assert req['outcome'] == 'done' and req['status'] == 200, (path, 'target request did not succeed', req['outcome'], req['status'])
    assert t4mark['detail']['boardId'] == cfg['boardId'] and t4mark['detail']['topicId'] == cfg['topicId'], path
    if t5mark is not None:
        assert t5mark['detail']['boardId'] == cfg['boardId'] and t5mark['detail']['topicId'] == cfg['topicId'], path
        assert t0 <= req['t0'] <= req['tDone'] <= oldt3['t'] <= t4mark['t'] <= t5mark['t'], path
    else:
        assert t0 <= req['t0'] <= req['tDone'] <= oldt3['t'] <= t4mark['t'], path
    corrected_t3_ms = round(req['tDone'] - t0, 3)
    t4_ms = round(t4mark['t'] - t0, 3)
    t5_ms = round(t5mark['t'] - t0, 3) if t5mark is not None else None
    return {
        'rawPath': path.relative_to(DOC).as_posix(), 'rawSha256': sha256_file(path),
        'targetRequest': {'id': target_id, 'kind': req['kind'], 'method': req['method'], 'boardId': req['boardId'], 'topicId': raw['config']['topicId'], 't0': req['t0'], 'tResponse': req['tResponse'], 'tDone': req['tDone'], 'status': req['status'], 'outcome': req['outcome'], 'bytes': req.get('bytes')},
        'T0': t0, 'oldT2Mark': oldt2['t'], 'oldT3Mark': oldt3['t'], 'oldReportedT2ToT3Ms': round(oldt3['t'] - oldt2['t'], 3),
        'correctedT2Ms': round(req['t0'] - t0, 3), 'oldT2DiscoveryLagMs': round(oldt2['t'] - req['t0'], 3),
        'requestDurationMs': round(req['tDone'] - req['t0'], 3),
        'correctedT3Ms': corrected_t3_ms, 't4Ms': t4_ms, 't5Ms': t5_ms,
        't4MinusRequestT2Ms': round(t4_ms - round(req['t0'] - t0, 3), 3),
        't4MinusOldT2MarkMs': round(t4mark['t'] - oldt2['t'], 3),
        'postResponseWaitToT4Ms': round(t4_ms - corrected_t3_ms, 3),
        'postResponseWaitToT5Ms': round(t5_ms - corrected_t3_ms, 3) if t5_ms is not None else None,
        'tDiscoveryLagAfterT3Ms': round(oldt3['t'] - req['tDone'], 3),
        'interpretation': 'T4 = first sampled rAF after the body completion with a mounted positive-area board viewport. T4-T3 is post-response wait, not attributable to Vue/backend/eliminable loss. Old T2/T3 mark values were rAF discovery times, not necessarily the issue/body-complete instants; the same request raw timestamps are authoritative.'
    }

def recompute(data_dir):
    out = {'schema': 'qio-phase4a3-closeout-r1-opening-v1', 'sourceBaseline': 'f339ef2cd65b7fab2904625aebd59e83a0b62ffc', 'productionBaseline': '5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f', 'method': {'requestDurationMs': 'target_request.tDone - target_request.t0', 'correctedT3Ms': 'target_request.tDone - T0', 'postResponseWaitMs': 'T4ms - correctedT3Ms', 'aggregation': 'median of per-round differences; do not subtract separately rounded medians'}, 'scenarios': {}, 'interpretationLimits': ['T3 is a body-read completion observation on the browser clock. This does not isolate backend CPU, serialization, local HTTP, or browser parsing.', 'Post-response wait to T4 is un-attributed; historical probe active decode may have participated and Vue rendering/backend/practical eliminable loss are not established.', 'Original raw files are unchanged; T2/T3 marks inside them retain historical semantics.']}
    for sc in SCENARIOS:
        paths = sorted((data_dir / sc).glob('r*/opening.json'))
        assert paths, ('no raw opening files', sc)
        rows = []
        for p in paths:
            r = verify_round(p); r['round'] = int(p.parent.name[1:]); rows.append(r)
        out['scenarios'][sc] = {
            'rounds': rows,
            'medians': {k: stats([r[k] for r in rows]) for k in ('oldReportedT2ToT3Ms','requestDurationMs','correctedT2Ms','correctedT3Ms','t4Ms','t5Ms','postResponseWaitToT4Ms','postResponseWaitToT5Ms','tDiscoveryLagAfterT3Ms','oldT2DiscoveryLagMs')},
            'requestIdsAndBoardIdsVerifyPerRound': True
        }
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--data-dir', type=Path, default=DATA); ap.add_argument('--out', type=Path, default=None)
    args = ap.parse_args(); result = recompute(args.data_dir)
    out = args.out or (args.data_dir / 'closeout' / 'r1-opening-recompute.json'); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    summary = {sc: {k: v['median'] for k, v in x['medians'].items()} for sc, x in result['scenarios'].items()}
    print(json.dumps(summary, ensure_ascii=False, indent=2)); print('wrote', out)

if __name__ == '__main__':
    main()
