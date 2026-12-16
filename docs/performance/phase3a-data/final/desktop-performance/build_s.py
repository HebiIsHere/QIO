# -*- coding: utf-8 -*-
"""Build S Tauri Release from fd75a29e source + S dist in Agent-B-owned dir, under performance.lock."""
import os, sys, json, time, shutil, subprocess, hashlib, traceback, datetime
from pathlib import Path
sys.path.insert(0, r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/runtime')
from performance_lock import PerformanceLock
AGENT_B = Path(r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B')
DESK = AGENT_B / 'raw' / 'desktop'
BUILD = DESK / 's-build'
SRC_WT = Path(r'D:/qio-dev/worktrees/qio-p3a-win-t')
CLOSEOUT_TARGET = Path(r'D:/qio-dev/QIO_Phase3A_Closeout/raw/build/tauri-target')
OUT = DESK / 's-build' / 'build.json'
LOG = DESK / 's-build' / 'cargo-build.log'
res = {'started': datetime.datetime.now().astimezone().isoformat(timespec='seconds'), 'steps': [], 'errors': []}
def save(): OUT.parent.mkdir(parents=True, exist_ok=True); OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
def log(msg, **kw): res['steps'].append({'t': datetime.datetime.now().astimezone().isoformat(timespec='seconds'), 'msg': msg, **kw}); print(msg, json.dumps(kw, ensure_ascii=False)[:600], flush=True); save()
def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''): h.update(chunk)
    return h.hexdigest()
def dir_manifest(root):
    root = Path(root); rows = []
    for p in sorted(root.rglob('*')):
        if p.is_file(): rows.append({'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size, 'sha256': sha256_file(p)})
    h = hashlib.sha256()
    for r in rows: h.update((r['path'] + ':' + r['sha256'] + '\n').encode())
    return {'fileCount': len(rows), 'totalBytes': sum(r['bytes'] for r in rows), 'manifestSha256': h.hexdigest(), 'files': rows}
lock = PerformanceLock(owner='Agent-B', task='windows-desktop-performance')
try:
    log('acquiring_lock')
    lock.acquire(timeout_s=7200)
    res['lock'] = {'acquiredAt': lock.acquired_at, 'token': lock.token}; log('lock_acquired', at=lock.acquired_at)
    # record source identity
    res['source'] = {'worktree': str(SRC_WT), 'gitHead': subprocess.check_output(['git', '-C', str(SRC_WT), 'rev-parse', 'HEAD'], text=True).strip(), 'statusShort': subprocess.check_output(['git', '-C', str(SRC_WT), 'status', '--short'], text=True).strip()}
    log('source_recorded', gitHead=res['source']['gitHead'])
    # copy source + dist into Agent-B-owned build dir
    if BUILD.exists(): shutil.rmtree(BUILD)
    (BUILD / 'frontend').mkdir(parents=True, exist_ok=True)
    log('copying_src_tauri')
    shutil.copytree(SRC_WT / 'frontend' / 'src-tauri', BUILD / 'frontend' / 'src-tauri', ignore=shutil.ignore_patterns('target'))
    log('copying_s_dist')
    shutil.copytree(SRC_WT / 'frontend' / 'dist', BUILD / 'frontend' / 'dist')
    res['dist'] = dir_manifest(BUILD / 'frontend' / 'dist'); log('dist_manifest', fileCount=res['dist']['fileCount'], totalBytes=res['dist']['totalBytes'], manifestSha256=res['dist']['manifestSha256'])
    res['srcTauri'] = dir_manifest(BUILD / 'frontend' / 'src-tauri'); log('src_tauri_manifest', fileCount=res['srcTauri']['fileCount'], manifestSha256=res['srcTauri']['manifestSha256'])
    # seed cargo target cache from closeout target (read-only source) to Agent-B target
    target = BUILD / 'target'
    if (target / 'release' / 'deps').exists():
        log('target_cache_already_present', dst=str(target))
    else:
        log('copying_target_cache', src=str(CLOSEOUT_TARGET), dst=str(target))
        rc = subprocess.run(['robocopy', str(CLOSEOUT_TARGET), str(target), '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/nc', '/ns', '/np', '/R:1', '/W:1'], capture_output=True, text=True, timeout=1800)
        res['targetCopy'] = {'exit': rc.returncode, 'tail': (rc.stdout or '')[-500:]}; log('target_cache_copied', exit=rc.returncode)
        if rc.returncode >= 8: raise RuntimeError('robocopy target cache failed exit ' + str(rc.returncode))
    # cargo build via .bat (avoids cmd quoting issues)
    env = os.environ.copy(); env['CARGO_TARGET_DIR'] = str(target); env['RUSTFLAGS'] = '-C target-cpu=native'
    manifest = BUILD / 'frontend' / 'src-tauri' / 'Cargo.toml'
    bat = BUILD / 'build_s.bat'
    bat.write_text('@echo off\r\ncall "D:\\VisualStudio\\product\\VC\\Auxiliary\\Build\\vcvars64.bat" >nul\r\ncargo build --release --manifest-path "' + str(manifest) + '" --features custom-protocol\r\nexit /b %ERRORLEVEL%\r\n', encoding='ascii')
    cmd = 'cmd.exe /c ' + str(bat)
    res['cargoCommand'] = 'call vcvars64.bat && cargo build --release --manifest-path ' + str(manifest) + ' --features custom-protocol'; res['cargoBat'] = str(bat); res['cargoEnv'] = {'CARGO_TARGET_DIR': str(target), 'RUSTFLAGS': '-C target-cpu=native'}
    log('cargo_start', cmd=cmd)
    t0 = time.time()
    with open(LOG, 'wb') as lf:
        cp = subprocess.run(['cmd.exe', '/c', str(bat)], env=env, stdout=lf, stderr=subprocess.STDOUT, timeout=3600)
    res['cargoExit'] = cp.returncode; res['cargoSeconds'] = round(time.time()-t0, 1); log('cargo_done', exit=cp.returncode, seconds=res['cargoSeconds'])
    if cp.returncode != 0: raise RuntimeError('cargo build failed exit ' + str(cp.returncode) + '; see ' + str(LOG))
    built = target / 'release' / 'qio.exe'
    if not built.exists(): raise RuntimeError('built exe missing: ' + str(built))
    native_s = DESK / 'native-S'; native_s.mkdir(parents=True, exist_ok=True)
    dst_exe = native_s / 'qio-S.exe'; shutil.copy2(built, dst_exe)
    sidecar_src = Path(r'D:/qio-dev/QIO_Phase3A_Closeout/raw/build/tauri-target/release/qio-backend.exe')
    shutil.copy2(sidecar_src, native_s / 'qio-backend.exe')
    res['artifact'] = {'path': str(dst_exe), 'bytes': dst_exe.stat().st_size, 'sha256': sha256_file(dst_exe), 'sidecarSha256': sha256_file(native_s / 'qio-backend.exe'), 'sidecarBytes': (native_s / 'qio-backend.exe').stat().st_size}
    log('artifact_ready', **res['artifact'])
    res['ok'] = True
except Exception as ex:
    res['errors'].append(traceback.format_exc()[-3000:]); print('BUILD_ERROR', res['errors'][-1], flush=True)
finally:
    try:
        lock.release(); res['lock']['releasedAt'] = datetime.datetime.now().astimezone().isoformat(timespec='seconds'); log('lock_released')
    except Exception as ex: print('lock release err', ex)
    res['finished'] = datetime.datetime.now().astimezone().isoformat(timespec='seconds'); save()
print('S_BUILD_OK' if res.get('ok') else 'S_BUILD_FAILED')