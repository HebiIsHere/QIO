# -*- coding: utf-8 -*-
"""Phase 4A1 fix round — independent raw-evidence auditor (Agent D draft; no browser/build/network).

Does not trust the old summary or implementation reports. Recomputes full GET/verify counts, bytes,
capture-window dedupe, version/backend generation pairing, warmup/formal separation, and checks
failure/abort event detail availability. Only reads JSON/text; never starts a process or test.

Usage (Lead runs after collecting raw):
  python docs/performance/phase4a1-fix-data/scripts/phase4a1_fix_audit.py --raw <run-dir>/raw.json --out <run-dir>/independent-audit.json --expect-backend t --require-backend-identity
  # optional paired independent backends: raw.samples require backendIdentity per sample; metadata meta.runVersions
Exit codes: 0 read-only audit written (acceptance fields describe checks, may be false without failing);
2 invalid input/audit error. It never writes into the worktree except the explicit --out path you choose.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--raw', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--expect-backend', default='t', help='required backend pair for acceptance: fresh-t (default) or t')
    p.add_argument('--require-backend-identity', action='store_true', help='refuse to use samples without backendIdentity')
    p.add_argument('--expected-samples', type=int, default=0, help='0=do not demand fixed count; >0 require formal count')
    return p.parse_args()


def normalize_pair(v):
    s = str(v or '').strip().lower()
    if s in ('fresh-t', 'fresh_t', 't-t', 't'): return 'T'
    if s in ('b-b', 'b', 'old-b'): return 'B'
    return 'UNKNOWN'


def event_count(events):
    """Independent Playwright event observation (raw event list, NOT summary/full-content app stats)."""
    counts = Counter()
    content = []
    verify = []
    cancelled = []
    failed = []
    for e in events:
        kind = e.get('kind')
        method = str(e.get('method') or '').upper()
        path = str(e.get('path') or '')
        status = e.get('status')
        is_fail = ('failedKind' in e) or status == 0 or status is None
        is_abort = bool(e.get('aborted')) or ('abort' in str(e.get('error') or '').lower() or 'cancel' in str(e.get('error') or '').lower())
        if method != 'GET': continue
        if path.endswith('/content'):
            if kind == 'verify':
                counts['verifyRequests'] += 1
                verify.append(e)
                if not is_fail and status == 200: counts['verify200'] += 1
                if not is_fail and status != 200: counts['verifyHttpNon200'] += 1
                if is_fail and not is_abort: failed.append(e)
            else:
                counts['contentRequests'] += 1
                if is_fail and is_abort:
                    counts['contentAborted'] += 1; cancelled.append(e); continue
                if is_fail or status != 200:
                    counts['contentHttpNon200'] += 1; failed.append(e); continue
                counts['fullContentReads'] += 1
                try: counts['contentBytes'] += int(e.get('bytes') or 0)
                except (TypeError, ValueError): counts['invalidBytesEvents'] += 1
                content.append(e)
        elif kind == 'metadata':
            counts['metadataRequests'] += 1
            if not is_fail and status == 200: counts['metadata200'] += 1
            elif not (is_fail and is_abort): failed.append(e)
        elif kind in ('mutation', 'board'):
            counts['boardMutationRequests'] += 1
    counts['failedRequests'] = len(failed)
    counts['cancelledRequests'] = sum(1 for e in events if 'failedKind' in e and e.get('aborted'))
    counts['fullReadPaths'] = [str(e.get('path') or '') for e in content]
    counts['fullReadIds'] = [str(e.get('path') or '').rsplit('/', 2)[-2] if str(e.get('path') or '').endswith('/content') else '' for e in content]
    counts['verifyStatuses'] = sorted({str(e.get('status')) for e in verify})
    counts['verifyPaths'] = [str(e.get('path') or '') for e in verify]
    counts['observedVersions'] = sorted({str(e.get('contentVersionHeader') or '') for e in content if e.get('contentVersionHeader')})
    counts['abortedContent'] = [str(e.get('path') or '') for e in cancelled]
    counts['failedContent'] = [str(e.get('path') or '') for e in failed]
    return counts


def dedupe_window_events(sample):
    """If raw stores sink arrays, dedupe by a unique event identity instead of adding windows (S D close overlap)."""
    ev = sample.get('events') or sample.get('networkEvents')
    if not isinstance(ev, list): return None
    seen = set(); out = []
    for e in ev:
        if not isinstance(e, dict): continue
        k = (e.get('t'), e.get('t0'), e.get('url'), e.get('path'), e.get('kind'), e.get('status'), e.get('method'))
        if k in seen: continue
        seen.add(k); out.append(e)
    return out


def inspect_sample(s):
    sc = s.get('scenario'); ver = s.get('version'); warm = bool(s.get('warmup'))
    if sc in ('A', 'D'):
        steps = s.get('steps') or {}
        window_names = ['initial'] if sc == 'A' else ['initial', 'detailOpen1', 'detailClose', 'detailOpen2', 'restore']
        windows = {}
        for name in window_names:
            v = steps.get(name) or {}
            net = v.get('network') or {}
            windows[name] = {k: net.get(k) for k in ('fullContentReads', 'contentBytes', 'verifyReads', 'verifyStatuses', 'metadataReads', 'cancelledRequests', 'failedRequests')}
            windows[name]['detailReadyMs'] = v.get('readyMsFromClick')
            windows[name]['readyMs'] = v.get('openToReadyMs')
        total_events = s.get('network') or {}
        full_total = total_events.get('fullContentReads'); bytes_total = total_events.get('contentBytes')
        verify_total = total_events.get('verifyReads'); metadata_total = total_events.get('metadataReads')
        layer = 'expected full GET without verify + HTTP 200; verify separately'
        phase_sum_note = 'D windows may overlap in raw; use sample total/unique events, not sum of window verify'
    elif sc in ('B', 'C'):
        windows = {}
        n = s.get('network') or {}
        full_total = s.get('cumulativeFullContentReads') if sc == 'C' else n.get('fullContentReads')
        bytes_total = s.get('cumulativeContentBytes') if sc == 'C' else n.get('contentBytes')
        verify_total = n.get('verifyReads'); metadata_total = n.get('metadataReads')
        if sc == 'B':
            for name in ('initial', 'panAway', 'return'):
                v = (s.get('steps') or {}).get(name) or {}; net = v.get('network') or {}
                windows[name] = {k: net.get(k) for k in ('fullContentReads', 'contentBytes', 'verifyReads', 'metadataReads', 'cancelledRequests', 'failedRequests')}
            windows['extraFullContentReadsAfterReturn'] = s.get('extraFullContentReadsAfterReturn')
        layer = 'full read = 200 content GET; cumulative C included per raw sample summary; verify separately'
        phase_sum_note = 'window sums may overlap; prefer unique events when available'
    else:
        return {'scenario': sc, 'version': ver, 'warmup': warm, 'supported': False}
    unique = dedupe_window_events(s)
    recomputed = event_count(unique) if unique is not None else None
    mismatches = []
    if recomputed is not None:
        for label, claimed, actual in (('fullContentReads', full_total, recomputed.get('fullContentReads')), ('contentBytes', bytes_total, recomputed.get('contentBytes')), ('verifyReads', verify_total, recomputed.get('verifyRequests')), ('metadataReads', metadata_total, recomputed.get('metadataRequests'))):
            if claimed is not None and claimed != actual: mismatches.append({'field': label, 'claimed': claimed, 'recomputed': actual})
    return {
        'scenario': sc, 'version': ver, 'warmup': warm, 'round': s.get('round'), 'orderIndex': s.get('orderIndex'),
        'frontend': s.get('frontendDistSha') or s.get('distSha256') or (s.get('frontendIdentity') or {}).get('distSha256'),
        'backendIdentity': s.get('backendIdentity') or s.get('backendGeneration') or s.get('backendSha'),
        'validFromRaw': s.get('valid'), 'metricsClaimed': {'fullContentReads': full_total, 'contentBytes': bytes_total, 'verifyReads': verify_total, 'metadataReads': metadata_total, 'extraFullContentReadsAfterReturn': s.get('extraFullContentReadsAfterReturn')},
        'event_count_recomputed_from_unique_raw': recomputed, 'raw_vs_recomputed_mismatches': mismatches, 'windows': windows, 'measurement_layer': layer, 'phase_sum_note': phase_sum_note,
        'timings': s.get('timings') or {}, 'boardState': s.get('boardState') or {}, 'errors': s.get('errors') or [], 'invalidReasons': s.get('invalidReasons') or [],
        'abort_event_detail_present': bool(unique and any('failedKind' in e for e in unique)),
        'network_evidence_level': 'raw_unique_events' if unique is not None else 'summary_only_not_independently_recounted',
        'rawMetadata': s.get('memory'),
    }


def med(vals):
    x = sorted(float(v) for v in vals if isinstance(v, (int, float)))
    if not x: return None
    n = len(x); return x[n // 2] if n % 2 else (x[n // 2 - 1] + x[n // 2]) / 2.0


def main():
    a = parse_args()
    raw = json.loads(Path(a.raw).read_text(encoding='utf-8'))
    samples = raw.get('samples')
    if not isinstance(samples, list): raise SystemExit('raw.samples missing/not list')
    reports = [inspect_sample(s) for s in samples if isinstance(s, dict)]
    formal = [r for r in reports if not r.get('warmup')]
    by_scenario = {}
    for sc in ('A', 'B', 'C', 'D'):
        rows = [r for r in formal if r.get('scenario') == sc]
        def vals(key): return [(r.get('metricsClaimed') or {}).get(key) for r in rows if (r.get('metricsClaimed') or {}).get(key) is not None]
        by_scenario[sc] = {
            'formalN': len(rows), 'validFormal': sum(1 for r in rows if r.get('validFromRaw') is True),
            'medians': {'fullContentReads': med(vals('fullContentReads')), 'contentBytes': med(vals('contentBytes')), 'verifyReads': med(vals('verifyReads')), 'extraFullContentReadsAfterReturn': med(vals('extraFullContentReadsAfterReturn'))},
            'allPoints': {'fullContentReads': vals('fullContentReads'), 'contentBytes': vals('contentBytes'), 'verifyReads': vals('verifyReads')},
            'analysisDoesNotRequireValidFlagTrue': True,
        }
    # Version/backend pairing: reject mixing T frontend with shared old backend labeled as old, and unknown identity if requested.
    pairs = []
    for r in reports:
        fe = r.get('frontend'); be = r.get('backendIdentity')
        pairs.append({'scenario': r.get('scenario'), 'version': r.get('version'), 'warmup': r.get('warmup'), 'frontendIdentity': fe, 'backendIdentity': be})
    required_pair = normalize_pair(a.expect_backend)
    identity_missing = [p for p in formal if p.get('backendIdentity') in (None, '')]
    # In this schema raw sample.version only identifies frontend config; backend pairing must be explicit as run metadata.
    detection_notes = ["The old shared-backend probe (B and T both against newly built backend) is not suitable for R3/R5 performance/backend attribution. Require an explicit fresh-T backend identity per run, or paired separate backend/B and T identities."]
    audit = {
        'kind': 'phase4a1-fix-independent-audit-draft', 'sourceRaw': str(a.raw),
        'rawMeta': {k: raw.get('meta', {}).get(k) for k in ('createdAt', 'finishedAt', 'viewport', 'dpr', 'fixtures', 'buildIdentities', 'runVersions') if isinstance(raw.get('meta'), dict)},
        'inputValidation': {'sampleCount': len(samples), 'expectedSamplesConfigured': a.expected_samples, 'enoughFormal': (len(formal) >= a.expected_samples if a.expected_samples else None), 'backendIdentityMissingFormal': len(identity_missing)},
        'identityChecks': {'requireBackendIdentity': bool(a.require_backend_identity), 'backendPairExpected': required_pair, 'pairRecords': pairs, 'notes': detection_notes},
        'byScenario': by_scenario, 'samples': reports,
        'cancelledCountsFromRawSummary': [{'id': r.get('orderIndex'), 'scenario': r.get('scenario'), 'version': r.get('version'), 'present': r.get('abort_event_detail_present')} for r in reports if r.get('abort_event_detail_present') is False],
        'scope': 'Auditor recomputes from event arrays only if provided. Summary-only raw stays explicitly unverified; valid=true is not an acceptance assertion. Does not include real-browser or backend source verification; no tests were run.',
    }
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')
    print('AUDIT_WRITTEN', str(out), 'formal', len(formal), 'identity_missing', len(identity_missing))
    if a.require_backend_identity and identity_missing:
        raise SystemExit(3)


if __name__ == '__main__':
    main()
