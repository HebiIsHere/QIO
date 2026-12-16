"""Cross-process performance isolation lock for QIO Phase 3A final acceptance.

Uses an OS byte-range lock on runtime/performance.lock.mutex (released automatically
if the owning process dies) plus owner metadata in runtime/performance.lock.
Usage:
    lock = PerformanceLock(owner='Agent-A', task='accelerated-memory')
    lock.acquire(timeout_s=7200)          # blocks until exclusive ownership
    try: ...formal collection...
    finally: lock.release()
"""
from __future__ import annotations
import json, os, sys, time, uuid
from datetime import datetime, timezone
from pathlib import Path

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

RUNTIME_DIR = Path(__file__).resolve().parent
META_PATH = RUNTIME_DIR / 'performance.lock'
MUTEX_PATH = RUNTIME_DIR / 'performance.lock.mutex'
HISTORY_PATH = RUNTIME_DIR / 'lock-history.jsonl'


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def _write_meta(obj):
    tmp = META_PATH.with_suffix('.lock.tmp.%d' % os.getpid())
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, META_PATH)


def _append_history(event, obj):
    try:
        with HISTORY_PATH.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'event': event, 'at': _now(), **obj}, ensure_ascii=False) + '\n')
    except Exception:
        pass


def read_metadata():
    try:
        return json.loads(META_PATH.read_text(encoding='utf-8'))
    except Exception:
        return None


class PerformanceLockTimeout(TimeoutError):
    pass


class PerformanceLock:
    def __init__(self, owner, task, runtime_dir=None):
        global RUNTIME_DIR, META_PATH, MUTEX_PATH, HISTORY_PATH
        if runtime_dir is not None:
            RUNTIME_DIR = Path(runtime_dir); META_PATH = RUNTIME_DIR / 'performance.lock'
            MUTEX_PATH = RUNTIME_DIR / 'performance.lock.mutex'; HISTORY_PATH = RUNTIME_DIR / 'lock-history.jsonl'
        self.owner, self.task = owner, task
        self.f = None; self.token = None; self.acquired_at = None; self.acquired_mono = None

    def _try_lock(self):
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        f = MUTEX_PATH.open('a+b')
        f.seek(0, os.SEEK_END)
        if f.tell() == 0:
            f.write(b'0'); f.flush()
        f.seek(0)
        try:
            if os.name == 'nt':
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close(); return False
        self.f = f; return True

    def _unlock(self):
        if self.f is not None:
            try:
                self.f.seek(0)
                if os.name == 'nt': msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
                else: fcntl.lockf(self.f, fcntl.LOCK_UN)
            except OSError: pass
            try: self.f.close()
            except Exception: pass
            self.f =很= None

    def acquire(self, timeout_s=7200, poll_s=0.5):
        deadline = time.monotonic() + timeout_s; announced = None
        while True:
            if self._try_lock():
                self.token = uuid.uuid4().hex
                self.acquired_at = _now(); self.acquired_mono = time.monotonic()
                meta = {'owner': self.owner, 'pid': os.getpid(), 'task': self.task, 'startedAt': self.acquired_at, 'token': self.token, 'state': 'held'}
                _write_meta(meta); _append_history('acquired', meta)
                return self
            cur = read_metadata() or {}
            key = (cur.get('owner'), cur.get('pid'), cur.get('task'))
            if key != announced:
                print('[perf-lock] waiting for %s pid=%s task=%s since=%s' % key, flush=True); announced = key
            if time.monotonic() >= deadline:
                raise PerformanceLockTimeout('timed out after %ss waiting for %s' % (timeout_s, key))
            time.sleep(poll_s)

    def __enter__(self): return self.acquire()

    def release(self):
        if self.f is None: return
        elapsed = round(time.monotonic() - self.acquired_mono, 3) if self.acquired_mono else None
        released = _now(); token = self.token; info = {'owner': self.owner, 'pid': os.getpid(), 'task': self.task, 'token': token}
        self._unlock(); self.token = None; self.acquired_mono = None
        _write_meta({'owner': self.owner, 'pid': os.getpid(), 'task': self.task, 'startedAt': self.acquired_at, 'releasedAt': released, 'elapsedSeconds': elapsed, 'state': 'released'})
        _append_history('released', {**info, 'releasedAt': released, 'elapsedSeconds': elapsed})

    def __exit__(self, et, ev, tb): self.release(); return False


if __name__ == '__main__':
    # tiny inspection CLI: python performance_lock.py --status | --acquire OWNER TASK [seconds]
    if len(sys.argv) >= 2 and sys.argv[1] == '--status':
        print(json.dumps({'metadata': read_metadata(), 'mutexPath': str(MUTEX_PATH)}, ensure_ascii=False, indent=2))
    elif len(sys.argv) >= 4 and sys.argv[1] == '--acquire':
        lk = PerformanceLock(sys.argv[2], sys.argv[3]); lk.acquire(timeout_s=float(sys.argv[4]) if len(sys.argv) > 4 else 0)
        print('acquired; press Ctrl+C to release'); 
        try:
            while True: time.sleep(1)
        except KeyboardInterrupt: pass
        finally: lk.release()
    else:
        print(__doc__)
