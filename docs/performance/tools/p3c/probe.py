# -*- coding: utf-8 -*-
"""Phase 3C real-stack performance probe (local fake provider, isolated data dir).

Starts ONE backend (uvicorn) + ONE vite dev server + ONE headless Edge, runs a
single scenario (P1 long / P2 markdown / P3 segments) and writes a compact JSON
result. Instrumentation is observational only (clock.now wrapper injected via
VITE env, SSE byte counting in the Node fetch reader + browser receiver, and
the exported markdownPipeline wrapper).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
NODE_CANDIDATES = [os.environ.get('QIO_NODE', ''), r'C:\Program Files\nodejs\node.exe', r'C:\Program Files (x86)\nodejs\node.exe']
PY_CANDIDATES = [r'D:\qio-dev\qio\backend\.venv\Scripts\python.exe', sys.executable]


def pick_python():
    for c in PY_CANDIDATES:
        if c and Path(c).exists():
            p = subprocess.run([c, '-c', 'import fastapi, uvicorn, keyring, httpx'], capture_output=True, timeout=120)
            if p.returncode == 0:
                return c
    raise SystemExit('no python with backend deps')


def pick_node():
    for c in NODE_CANDIDATES:
        if c and Path(c).exists():
            return c
    found = shutil.which('node')
    if found:
        return found
    raise SystemExit('no node')


def port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(('127.0.0.1', port)) == 0


def http_json(url, method='GET', body=None, timeout=60):
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header('Content-Type', 'application/json')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8')
        return resp.status, (json.loads(raw) if raw else None)


def wait_http(url, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status < 500:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def kill_tree(proc):
    if proc is None:
        return
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True, timeout=60)
        else:
            proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=15)
    except Exception:
        pass


def system_mem():
    p = subprocess.run(['powershell', '-NoProfile', '-Command', "$m=Get-CimInstance Win32_OperatingSystem; $c=(Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average; [pscustomobject]@{freeGB=[math]::Round($m.FreePhysicalMemory/1MB,2); totalGB=[math]::Round($m.TotalVisibleMemorySize/1MB,2); cpu=[math]::Round($c,1)} | ConvertTo-Json -Compress"], capture_output=True, text=True, timeout=30)
    try:
        return json.loads(p.stdout.strip())
    except Exception:
        return {}


def rss_kb(pids):
    if os.name != 'nt':
        return {}
    out = {}
    for name, pid in pids.items():
        if not pid:
            continue
        p = subprocess.run(['powershell', '-NoProfile', '-Command', 'Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | Select-Object ProcessId,Name,WorkingSetSize | ConvertTo-Json -Compress' % (pid, pid)], capture_output=True, text=True, timeout=30)
        try:
            data = p.stdout.strip()
            rows = json.loads(data) if data else []
            if isinstance(rows, dict):
                rows = [rows]
            out[name] = sum(int(r.get('WorkingSetSize') or 0) for r in rows)
        except Exception:
            out[name] = None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--worktree', required=True)
    ap.add_argument('--label', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--scenario', required=True, choices=['p1', 'p2', 'p3'])
    ap.add_argument('--port-prefix', type=int, default=53)
    ap.add_argument('--perf-probe', action='store_true')
    ap.add_argument('--chunk-chars', type=int, default=0)
    ap.add_argument('--interval-ms', type=int, default=0)
    ap.add_argument('--md-chunk-chars', type=int, default=0)
    ap.add_argument('--md-interval-ms', type=int, default=0)
    args = ap.parse_args()
    worktree = Path(args.worktree).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    data_dir = out / 'data'
    if data_dir.exists():
        shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    temp = out / 'temp'
    temp.mkdir(exist_ok=True)
    fixture = out / 'fixture.txt'
    fixture.write_text('记录原文：常规任务三项；另有临时任务两项（图上标注与临时加急）。\n', encoding='utf-8')
    base_port = 20000 + args.port_prefix * 10
    P = {'provider': base_port + 1, 'backend': base_port + 2, 'vite': base_port + 3, 'edge': base_port + 4}
    for name, port in P.items():
        if port_open(port):
            raise SystemExit('%s:%d busy with another process; refuse to kill' % (name, port))
    python = pick_python()
    node = pick_node()
    env = dict(os.environ)
    env.update({'TEMP': str(temp), 'TMP': str(temp), 'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'})
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        env.pop(k, None)
    env['NO_PROXY'] = '127.0.0.1,localhost,::1'
    env['no_proxy'] = env['NO_PROXY']
    procs = {}
    result = {'label': args.label, 'scenario': args.scenario, 'worktree': str(worktree), 'ports': P,
              'head': subprocess.run(['git', '-C', str(worktree), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip(),
              'startedAt': time.strftime('%Y-%m-%dT%H:%M:%S'), 'status': 'starting', 'perfProbe': bool(args.perf_probe), 'resources': {}}
    try:
        provider_log = (out / 'provider.log').open('w', encoding='utf-8')
        procs['provider'] = subprocess.Popen([python, str(HERE / 'fake_stream_provider.py'), '--port', str(P['provider'])], cwd=str(HERE), stdout=provider_log, stderr=subprocess.STDOUT, env=env)
        if not wait_http('http://127.0.0.1:%d/__health' % P['provider'], 30):
            raise SystemExit('provider did not start')
        benv = dict(env)
        benv.update({'PYTHONPATH': str(worktree / 'backend' / 'src'), 'QIO_DATA_DIR': str(data_dir), 'QIO_PORT': str(P['backend']),
                     'QIO_DEV_INSECURE': '1', 'QIO_ENABLE_TEST_EVENTS': '1', 'QIO_PERF_PROBE': '1' if args.perf_probe else '0'})
        backend_log = (out / 'backend.log').open('w', encoding='utf-8')
        procs['backend'] = subprocess.Popen([python, '-B', '-m', 'uvicorn', 'agent.main:create_app', '--factory', '--host', '127.0.0.1', '--port', str(P['backend']), '--log-level', 'info'], cwd=str(worktree / 'backend'), env=benv, stdout=backend_log, stderr=subprocess.STDOUT)
        venv = dict(env)
        venv['VITE_QIO_BACKEND_URL'] = 'http://127.0.0.1:%d' % P['backend']
        venv['QIO_PERF_PROBE'] = '1' if args.perf_probe else '0'
        vite_log = (out / 'vite.log').open('w', encoding='utf-8')
        procs['vite'] = subprocess.Popen([node, 'node_modules/vite/bin/vite.js', '--port', str(P['vite']), '--strictPort', '--host', '127.0.0.1'], cwd=str(worktree / 'frontend'), env=venv, stdout=vite_log, stderr=subprocess.STDOUT)
        t0 = time.monotonic()
        if not wait_http('http://127.0.0.1:%d/api/health' % P['backend'], 420):
            raise SystemExit('backend not ready; see backend.log')
        result['backendReadySec'] = round(time.monotonic() - t0, 1)
        if not wait_http('http://127.0.0.1:%d/' % P['vite'], 240):
            raise SystemExit('vite not ready; see vite.log')
        api = 'http://127.0.0.1:%d' % P['backend']
        cred = None
        try:
            _, existing = http_json(api + '/api/credentials')
            items = (existing or {}).get('credentials') or []
            cred = items[0] if items else None
        except Exception:
            cred = None
        if not cred:
            _, created = http_json(api + '/api/credentials', method='POST', body={'provider': 'custom', 'endpoint': 'http://127.0.0.1:%d/v1' % P['provider'], 'secret': 'sk-qio038-p3c-fake-local-0001', 'default_model': 'fake-model', 'tags': ['main-loop']}, timeout=180)
            cred = created
        key_id = (cred or {}).get('key_id')
        if key_id:
            http_json(api + '/api/models/default', method='POST', body={'credential_id': key_id, 'model_id': 'fake-model'}, timeout=60)
        for path in ('/api/onboarding/seen', '/api/onboarding/complete'):
            try:
                http_json(api + path, method='POST', body={})
            except Exception:
                pass
        try:
            http_json(api + '/api/onboarding/hint', method='POST', body={'dismissed': True})
        except Exception:
            pass
        scenario_name = {'p1': 'long', 'p2': 'markdown', 'p3': 'segments'}[args.scenario]
        http_json('http://127.0.0.1:%d/__scenario' % P['provider'], method='POST', body={'name': scenario_name, 'fixture': str(fixture), 'chunk_chars': args.chunk_chars, 'interval_ms': args.interval_ms, 'markdown_chunk_chars': args.md_chunk_chars, 'markdown_interval_ms': args.md_interval_ms})
        result['status'] = 'running'
        cenv = dict(env)
        cenv.update({'P3C_WORKTREE': str(worktree), 'P3C_OUT': str(out), 'P3C_LABEL': args.label, 'P3C_SCENARIO': args.scenario,
                     'P3C_VITE': 'http://127.0.0.1:%d' % P['vite'], 'P3C_API': api, 'P3C_PROVIDER': 'http://127.0.0.1:%d' % P['provider'],
                     'P3C_EDGE_PORT': str(P['edge']), 'P3C_PERF_PROBE': '1' if args.perf_probe else '0'})
        t_start = time.monotonic()
        cp = subprocess.run([node, str(HERE / 'probe.mjs')], cwd=str(HERE), env=cenv, capture_output=True, text=True, timeout=900)
        (out / 'probe.stdout.log').write_text((cp.stdout or '') + '\n' + (cp.stderr or ''), encoding='utf-8')
        res_path = out / 'probe-result.json'
        if res_path.exists():
            result['probe'] = json.loads(res_path.read_text(encoding='utf-8'))
        result['probeExit'] = cp.returncode
        result['probeStdoutTail'] = (cp.stdout or '')[-2000:]
        result['probeStderrTail'] = (cp.stderr or '')[-3000:]
        result['elapsedSec'] = round(time.monotonic() - t_start, 1)
        result['resourcesAtEnd'] = {'system': system_mem(), 'rss': rss_kb({k: v.pid for k, v in procs.items()})}
        try:
            _, plog = http_json('http://127.0.0.1:%d/__log' % P['provider'])
            (out / 'provider-log.json').write_text(json.dumps(plog, ensure_ascii=False, indent=1), encoding='utf-8')
            reqs = (plog or {}).get('requests') or []
            result['modelCallsTotal'] = len(reqs)
            result['modelCalls'] = [{'seq': r.get('seq'), 'kind': r.get('kind'), 'stream': r.get('stream'), 'tool_count_available': r.get('tool_count_available'), 'planned_tool': r.get('planned_tool'), 'text_chars': r.get('text_chars'), 'received_at': r.get('received_at'), 'first_body_at': r.get('first_body_at'), 'completed_at': r.get('completed_at'), 'chunks': len(r.get('chunks') or []), 'bytes': r.get('bytes')} for r in reqs]
        except Exception as exc:
            result['providerLogError'] = str(exc)
        try:
            import sqlite3
            db = sqlite3.connect(str(data_dir / 'app.db'))
            db.row_factory = sqlite3.Row
            msgs = [dict(r) for r in db.execute("SELECT id, role, content_type, content, turn_id, fragment_id, answer_key, length(content) AS len, created_at FROM messages WHERE role IN ('assistant','user') ORDER BY rowid")]
            for m in msgs:
                m['contentHead'] = (m['content'] or '')[:80]
                m.pop('content', None)
            result['dbMessages'] = msgs
            try:
                result['dbAnswerSegments'] = [dict(r) for r in db.execute('SELECT answer_key, turn_id, topic_id, answer_id, delivery_epoch, status, sequence, completed_at, completed_message_id, length(content) AS len, segments_json FROM answer_segments ORDER BY rowid')]
            except Exception as exc:
                result['dbAnswerSegments'] = 'ERR: %s' % exc
            try:
                result['dbToolRecords'] = [{'tool_name': r['tool_name'], 'status': r['status'], 'turn_id': r['turn_id'], 'seq': r['seq'], 'created_at': r['created_at']} for r in db.execute('SELECT tool_name,status,turn_id,seq,created_at FROM tool_records ORDER BY rowid')]
            except Exception as exc:
                result['dbToolRecords'] = 'ERR: %s' % exc
            db.close()
        except Exception as exc:
            result['dbError'] = str(exc)
        result['status'] = 'done'
    except BaseException as exc:
        result['status'] = 'error'
        result['error'] = '%s: %s' % (type(exc).__name__, exc)
        for name in ('backend.log', 'vite.log', 'provider.log'):
            p = out / name
            if p.exists():
                result[name + 'Tail'] = p.read_text(encoding='utf-8', errors='replace')[-2500:]
    finally:
        for name in ('vite', 'backend', 'provider'):
            kill_tree(procs.get(name))
        time.sleep(0.6)
        result['portsAfter'] = {k: port_open(v) for k, v in P.items()}
        result['resources']['systemAfterKill'] = system_mem()
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
        print(json.dumps({'status': result.get('status'), 'out': str(out / 'result.json'), 'error': result.get('error'), 'probeExit': result.get('probeExit')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
