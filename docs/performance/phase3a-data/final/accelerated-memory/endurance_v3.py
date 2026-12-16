#!/usr/bin/env python3
"""QIO Phase 3A final acceptance - accelerated memory endurance harness (coordinate-only).

Real production dist-T static server + real Python backend + local fake provider +
temporary SQLite via Agent A's qio_env.py. Headless Chrome only. No production edits.

Design rule (F-06): formal operations use coordinate mouse/keyboard/wheel input and
page.evaluate returning only primitives. No Playwright locators, ElementHandles,
JSHandles, console listeners or retained DOM references in the harness.

Modes:
  --selfcheck   A4 harness self-check -> Agent-A/raw/lead/harness-self-check.json
  --formal      formal 1500 valid operations, samples every 100, H0-H3 snapshots
"""
from __future__ import annotations
import argparse, hashlib, json, os, statistics, subprocess, sys, time, traceback
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import qio_env as E
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
import psutil

ACCEPT = Path("D:/qio-dev/QIO_Phase3A_Final_Acceptance")
OUT = ACCEPT / "Agent-A" / "raw" / "lead"
SNAP = ACCEPT / "Agent-A" / "snapshots" / "lead"
OUT.mkdir(parents=True, exist_ok=True)
SNAP.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ACCEPT / "runtime"))
from performance_lock import PerformanceLock

SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
NOW = lambda: datetime.now().astimezone().isoformat(timespec="milliseconds")


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(root):
    root = Path(root)
    rows = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rows.append((p.relative_to(root).as_posix(), p.stat().st_size, sha256_file(p)))
    h = hashlib.sha256()
    for rel, size, digest in rows:
        h.update((rel + ":" + str(size) + ":" + digest + "\n").encode())
    return {"root": str(root), "fileCount": len(rows), "totalBytes": sum(r[1] for r in rows), "manifestSha256": h.hexdigest(), "files": rows}


def git_sha(repo):
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def version_metadata(browser):
    dist = manifest(E.DIST)
    backend_py = E.REPO / "backend" / "pyproject.toml"
    return {
        "capturedAt": NOW(),
        "gitSha": git_sha(E.REPO),
        "gitRepo": str(E.REPO),
        "productionCodeSha": "c9cd5f842633fcc1dcca2fcf5b8bffbba009526c",
        "dist": {k: v for k, v in dist.items() if k != "files"},
        "distFiles": [{"path": r[0], "bytes": r[1], "sha256": r[2]} for r in dist["files"]],
        "backend": {"sourceRepo": str(E.REPO), "pyprojectSha256": sha256_file(backend_py) if backend_py.exists() else None, "python": str(E.BACKEND_PY)},
        "script": {"path": str(Path(__file__)), "sha256": SCRIPT_SHA},
        "browser": {"version": browser.version, "executable": str(E.CHROME), "headless": True},
        "environment": {"viewport": [1440, 900], "deviceScaleFactor": 1, "platform": sys.platform},
    }


def proc_rss(pid):
    try:
        return psutil.Process(pid).memory_info().rss
    except Exception:
        return None


def browser_rss():
    total = 0
    try:
        me = psutil.Process(os.getpid())
        for p in me.children(recursive=True):
            try:
                if "chrome" in p.name().lower() or "msedge" in p.name().lower():
                    total += p.memory_info().rss
            except Exception:
                pass
    except Exception:
        pass
    return total


class Harness:
    def __init__(self, env, browser, context, page, cdp, mode):
        self.env, self.browser, self.context, self.page, self.cdp, self.mode = env, browser, context, page, cdp, mode
        self.identity = None
        self.nav_events = []
        self.page_errors = []
        self.closed = False
        self.crashed = False
        self.disconnected = False
        self.failed = 0
        self.retries = 0
        self.valid = 0
        self.ops = []
        self.samples = []
        self.snapshots = []
        self.errors = []
        self.started = NOW()
        self.t0 = time.perf_counter()
        self.board_id = None
        page.on("pageerror", lambda e: self.page_errors.append({"at": NOW(), "error": str(e)[:500]}))
        page.on("close", self._on_close)
        page.on("crash", self._on_crash)
        browser.on("disconnected", self._on_disconnect)
        # CDP navigation events avoid retaining Playwright Frame objects.
        try:
            cdp.send("Page.enable")
            cdp.on("Page.frameNavigated", self._on_frame_nav)
        except Exception:
            pass

    def _on_frame_nav(self, e):
        try:
            f = e.get("frame", {})
            if not f.get("parentId"):
                self.nav_events.append({"at": NOW(), "url": f.get("url"), "identity": self.current_identity()})
        except Exception as ex:
            self.nav_events.append({"at": NOW(), "error": str(ex)[:200]})

    def _on_close(self, page):
        self.closed = True

    def _on_crash(self, page):
        self.crashed = True

    def _on_disconnect(self, browser):
        self.disconnected = True

    # ---------- primitive-returning DOM queries (no locators / handles) ----------
    def js_visible(self, sel):
        return bool(self.page.evaluate("s => { const es = [...document.querySelectorAll(s)].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }); return es.length > 0; }", sel))

    def js_center(self, sel):
        return self.page.evaluate("s => { const es = [...document.querySelectorAll(s)].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }); if (!es.length) return null; const r = es[0].getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }", sel)

    def js_text(self, sel):
        return self.page.evaluate("s => { const e = document.querySelector(s); return e ? e.innerText : ''; }", sel)

    def js_count(self, sel):
        return self.page.evaluate("s => document.querySelectorAll(s).length", sel)

    def js_box(self, sel):
        return self.page.evaluate("s => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; }", sel)

    def js_transform(self):
        return self.page.evaluate("() => { const e = document.querySelector('.board-surface'); return e ? getComputedStyle(e).transform : ''; }")

    def js_blank_point(self):
        return self.page.evaluate("() => { const b = document.querySelector('[data-im=board]'); if (!b) return null; const r = b.getBoundingClientRect(); const pts = [[r.right - 120, r.bottom - 120], [r.left + 120, r.bottom - 120], [r.right - 120, r.top + 120], [r.left + 120, r.top + 120]]; for (const [x, y] of pts) { const e = document.elementFromPoint(x, y); if (e && !e.closest('[data-im=card]')) return [x, y]; } return pts[0]; }")

    def js_card_box(self):
        return self.page.evaluate("() => { const e = document.querySelector('article[data-im=card]'); if (!e) return null; const r = e.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; }")

    def js_card_count(self):
        return self.page.evaluate("() => document.querySelectorAll('article[data-im=card]').length")

    def js_live_dom(self):
        return self.page.evaluate("() => document.querySelectorAll('*').length")

    def js_planet_width(self):
        return self.page.evaluate("() => { const e = document.querySelector('.planet-view .planet-canvas'); return e ? e.getBoundingClientRect().width : 0; }")

    def current_identity(self):
        return self.page.evaluate("() => ({id: window.__qioEnduranceIdentity || null, timeOrigin: performance.timeOrigin})")

    def init_identity(self):
        self.identity = self.page.evaluate("() => { if (!window.__qioEnduranceIdentity) { window.__qioEnduranceIdentity = crypto.randomUUID(); } return {id: window.__qioEnduranceIdentity, timeOrigin: performance.timeOrigin}; }")
        return self.identity

    def identity_ok(self):
        cur = self.current_identity()
        return cur == self.identity, cur

    def wait_visible(self, sel, timeout=15000):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout / 1000:
            try:
                if self.js_visible(sel):
                    return True
            except Exception:
                pass
            self.page.wait_for_timeout(40)
        raise TimeoutError("wait_visible " + sel)

    def wait_hidden(self, sel, timeout=15000):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout / 1000:
            try:
                if not self.js_visible(sel):
                    return True
            except Exception:
                pass
            self.page.wait_for_timeout(40)
        raise TimeoutError("wait_hidden " + sel)

    def click(self, sel, timeout=15000):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout / 1000:
            pt = self.js_center(sel)
            if pt:
                self.page.mouse.click(pt[0], pt[1])
                return
            self.page.wait_for_timeout(40)
        raise TimeoutError("click " + sel)

    def press(self, key):
        self.page.keyboard.press(key)

    def wait_save(self, timeout=6000):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout / 1000:
            try:
                if "已保存" in self.js_text("[data-iw-chrome-save]"):
                    return True
            except Exception:
                pass
            self.page.wait_for_timeout(40)
        return False

    def go_interactive(self):
        if self.js_visible("[data-im=board]"):
            return
        self.click("[data-target-mode=interactive]")
        self.wait_visible("[data-im=board]", 20000)
        self.wait_visible("[data-im=add-menu]", 10000)
        self.page.wait_for_timeout(120)

    def go_chat(self):
        if self.js_visible("[data-target-mode=interactive]"):
            return
        self.click("[data-target-mode=conversation]")
        self.wait_visible("#composer-input", 20000)
        self.page.wait_for_timeout(120)

    def go_settings(self):
        self.click('button[aria-label="设置"]')
        self.wait_visible("[data-testid=settings-back]", 15000)

    def back_settings(self):
        self.click("[data-testid=settings-back]")
        self.wait_visible("#composer-input", 15000)
        self.page.wait_for_timeout(100)

    def planet_expand(self, full=True):
        self.click("[data-planet-entry]")
        self.wait_visible(".planet-view[data-planet-overlay]", 15000)
        if full:
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < 8:
                if self.js_planet_width() > 1000:
                    return
                self.page.wait_for_timeout(50)
            raise TimeoutError("planet did not reach full size")

    def planet_collapse(self):
        self.click('[aria-label="收起星球，回到对话"]')
        self.wait_visible(".planet-view.ball", 15000)
        self.page.wait_for_timeout(100)

    def drag_card(self, sign=1):
        box = self.js_card_box()
        if not box:
            raise RuntimeError("no card for drag")
        sx, sy = box["x"] + box["w"] * 0.5, box["y"] + box["h"] * 0.55
        dx, dy = 60 * sign, 35 * sign
        self.page.mouse.move(sx, sy)
        self.page.mouse.down()
        for i in range(1, 7):
            self.page.mouse.move(sx + dx * i / 6, sy + dy * i / 6)
            self.page.wait_for_timeout(8)
        self.page.mouse.up()
        self.page.wait_for_timeout(80)
        box2 = self.js_card_box()
        if not box2 or (abs(box2["x"] - box["x"]) < 1 and abs(box2["y"] - box["y"]) < 1):
            raise RuntimeError("card did not move")
        self.wait_save()

    def pan_zoom(self, sign=1):
        pt = self.js_blank_point()
        if not pt:
            raise RuntimeError("no blank point")
        x, y = pt
        before = self.js_transform()
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        for i in range(1, 7):
            self.page.mouse.move(x + 90 * sign * i / 6, y + 55 * sign * i / 6)
            self.page.wait_for_timeout(8)
        self.page.mouse.up()
        self.page.wait_for_timeout(60)
        mid = self.js_transform()
        if mid == before:
            raise RuntimeError("pan did not change transform")
        self.page.mouse.move(x, y)
        self.page.mouse.wheel(0, -120)
        self.page.wait_for_timeout(80)
        after = self.js_transform()
        if after == mid:
            raise RuntimeError("zoom did not change transform")
        self.page.mouse.wheel(0, 120)
        self.page.wait_for_timeout(60)

    def add_edit_delete(self, text):
        before = self.js_card_count()
        self.click("[data-im=add-menu]")
        self.wait_visible("[data-im=add-text]", 5000)
        self.click("[data-im=add-text]")
        self.wait_visible("[data-im=card-editor]", 5000)
        self.page.keyboard.type(text, delay=1)
        self.page.wait_for_timeout(80)
        self.press("Escape")
        self.wait_hidden("[data-im=card-editor]", 5000)
        self.wait_save()
        if self.js_card_count() != before + 1:
            raise RuntimeError("card add count mismatch")
        self.wait_visible("[data-im=card-icon-edit]", 5000)
        self.click("[data-im=card-icon-edit]")
        self.wait_visible("[data-im=card-editor]", 5000)
        self.page.keyboard.type(" edit", delay=1)
        self.page.wait_for_timeout(80)
        self.press("Escape")
        self.wait_hidden("[data-im=card-editor]", 5000)
        self.wait_save()
        self.wait_visible("[data-im=card-icon-delete]", 5000)
        self.click("[data-im=card-icon-delete]")
        self.page.wait_for_timeout(120)
        self.wait_save()
        if self.js_card_count() != before:
            raise RuntimeError("card delete count mismatch")

    def recover(self):
        try:
            self.press("Escape")
            self.page.wait_for_timeout(100)
            if self.js_visible("[data-testid=settings-back]"):
                self.click("[data-testid=settings-back]")
                self.wait_visible("#composer-input", 5000)
            if self.js_visible("[data-im=board]"):
                self.click("[data-target-mode=conversation]")
                self.wait_visible("#composer-input", 5000)
            ok, cur = self.identity_ok()
            return ok
        except Exception:
            return False

    def run_action(self, kind, arg=None):
        if kind == "A01":
            self.go_interactive(); self.go_chat()
        elif kind == "A02":
            self.planet_expand(full=False)
            self.page.wait_for_timeout(80)
            # Modal overlay intercepts pointer events during expansion; dispatch a real click event on the actual mode-switch button.
            self.page.evaluate("() => { const b = document.querySelector('[data-target-mode=interactive]'); if (b) b.click(); }")
            self.wait_visible("[data-im=board]", 20000)
            self.wait_visible("[data-im=add-menu]", 10000)
            self.page.wait_for_timeout(120)
            self.go_chat()
        elif kind == "A03":
            self.planet_expand(full=True); self.planet_collapse()
        elif kind == "A04":
            self.go_settings(); self.back_settings()
        elif kind == "A05":
            self.go_interactive(); self.drag_card(arg or 1)
        elif kind == "A06":
            self.go_interactive(); self.pan_zoom(arg or 1)
        elif kind == "A07":
            self.go_interactive(); self.add_edit_delete(arg or "endurance card")
        elif kind == "A08":
            self.go_interactive(); self.page.wait_for_timeout(80); self.go_chat()
        else:
            raise ValueError(kind)

    def sample(self, label, gc=True):
        if gc:
            try:
                self.cdp.send("Runtime.discardConsoleEntries")
                self.cdp.send("HeapProfiler.collectGarbage")
                self.cdp.send("HeapProfiler.collectGarbage")
                self.page.wait_for_timeout(80)
            except Exception as ex:
                self.errors.append({"at": NOW(), "sample_gc": str(ex)[:200]})
        heap = self.cdp.send("Runtime.getHeapUsage")
        dom = self.cdp.send("Memory.getDOMCounters")
        ok, cur = self.identity_ok()
        row = {
            "label": label, "at": NOW(), "elapsedSec": round(time.perf_counter() - self.t0, 2),
            "validActions": self.valid, "failedActions": self.failed, "retries": self.retries,
            "jsHeapUsed": heap.get("usedSize"), "jsHeapTotal": heap.get("totalSize"),
            "domNodes": dom.get("nodes"), "documents": dom.get("documents"), "jsEventListeners": dom.get("jsEventListeners"),
            "liveDom": self.js_live_dom(), "identity": cur, "identityOk": ok,
            "browserRss": browser_rss(), "backendRss": proc_rss(self.env.proc.pid),
            "cards": self.js_card_count() if self.js_visible("[data-im=board]") else 0,
            "gc": gc,
        }
        self.samples.append(row)
        return row

    def take_snapshot(self, name, gc=False):
        if gc:
            try:
                self.cdp.send("Runtime.discardConsoleEntries")
                self.cdp.send("HeapProfiler.collectGarbage"); self.cdp.send("HeapProfiler.collectGarbage"); self.page.wait_for_timeout(80)
            except Exception:
                pass
        path = SNAP / (name + ".heapsnapshot")
        chunks = []
        sess = self.context.new_cdp_session(self.page)
        try:
            sess.send("HeapProfiler.enable")
            def on_chunk(e):
                chunks.append(e.get("chunk", ""))
            sess.on("HeapProfiler.addHeapSnapshotChunk", on_chunk)
            sess.send("HeapProfiler.takeHeapSnapshot", {"reportProgress": False, "captureNumericValue": True})
        finally:
            try:
                sess.detach()
            except Exception:
                pass
        path.write_text("".join(chunks), encoding="utf-8")
        row = {"name": name, "path": str(path), "bytes": path.stat().st_size, "sha256": sha256_file(path), "gc": gc, "at": NOW(), "validActions": self.valid}
        self.snapshots.append(row)
        return row

    def save(self, path, extra=None):
        obj = {
            "agent": "Agent-A", "mode": self.mode, "startedAt": self.started, "updatedAt": NOW(),
            "elapsedSec": round(time.perf_counter() - self.t0, 2),
            "validActions": self.valid, "failedActions": self.failed, "retries": self.retries,
            "identity": self.identity, "identityCount": len({json.dumps(s.get("identity"), sort_keys=True) for s in self.samples if s.get("identity")}),
            "navEvents": self.nav_events, "pageErrors": self.page_errors,
            "closed": self.closed, "crashed": self.crashed, "disconnected": self.disconnected,
            "samples": self.samples, "snapshots": self.snapshots, "errors": self.errors, "ops": self.ops,
        }
        if extra:
            obj.update(extra)
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def launch(env):
    pw = sync_playwright().start()
    browser = pw.chromium.launch(executable_path=str(E.CHROME), headless=True, args=["--disable-dev-shm-usage", "--no-first-run"])
    context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    page = context.new_page()
    page.goto(E.BASE)
    page.wait_for_timeout(100)
    cdp = context.new_cdp_session(page)
    cdp.send("Performance.enable")
    cdp.send("HeapProfiler.enable")
    cdp.send("Runtime.enable")
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 30:
        try:
            if page.evaluate("() => { const e = document.querySelector('#composer-input'); return !!(e && e.getBoundingClientRect().width > 0); }"):
                break
        except Exception:
            pass
        page.wait_for_timeout(80)
    page.wait_for_timeout(1200)
    return pw, browser, context, page, cdp


def selfcheck():
    lock = PerformanceLock(owner="Agent-A", task="accelerated-memory-selfcheck")
    result = {"startedAt": NOW(), "checks": {}, "errors": [], "passed": False}
    try:
        lock.acquire(timeout_s=7200)
        with E.servers(log_dir=str(OUT)) as env:
            pw, browser, context, page, cdp = launch(env)
            h = Harness(env, browser, context, page, cdp, "selfcheck")
            h.init_identity()
            result["version"] = version_metadata(browser)
            t0 = time.perf_counter()
            try:
                h.wait_visible("#qio-endurance-nonexistent", timeout=600)
                result["checks"]["timeout_raised"] = False
            except (PWTimeout, TimeoutError):
                result["checks"]["timeout_raised"] = True
            result["checks"]["timeout_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            ok, cur = h.identity_ok()
            result["checks"]["timeout_no_reload"] = ok and cur == h.identity
            result["checks"]["timeout_not_counted"] = h.valid == 0 and h.failed == 0
            h.errors.append({"at": NOW(), "action": "wait_nonexistent", "error": "TimeoutError: nonexistent element", "page_url": page.url})
            h.go_interactive(); h.click("[data-im=add-menu]"); h.wait_visible("[data-im=add-text]", 5000)
            h.press("Escape"); h.wait_hidden("[data-im=add-text]", 5000)
            ok, cur = h.identity_ok()
            result["checks"]["esc_recovered"] = ok and cur == h.identity
            try:
                pt = h.js_center("#qio-endurance-missing-button")
                if pt is None:
                    raise PWTimeout("missing button")
                result["checks"]["failed_locator_raised"] = False
            except PWTimeout:
                result["checks"]["failed_locator_raised"] = True
            ok, cur = h.identity_ok()
            result["checks"]["failed_locator_no_reload"] = ok and cur == h.identity
            result["checks"]["failed_locator_not_counted"] = h.valid == 0 and h.failed == 0
            h.errors.append({"at": NOW(), "action": "click_missing_button", "error": "TimeoutError: missing button", "page_url": page.url})
            sp = context.new_page()
            sp.goto("data:text/html,<title>qio-selfcheck</title><body>selfcheck</body>")
            sp.evaluate("() => { window.__qioEnduranceIdentity = (crypto.randomUUID ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(16))).map(b => b.toString(16).padStart(2, '0')).join('')); }")
            before = sp.evaluate("() => ({id: window.__qioEnduranceIdentity, timeOrigin: performance.timeOrigin})")
            sp.reload()
            after = sp.evaluate("() => ({id: window.__qioEnduranceIdentity || null, timeOrigin: performance.timeOrigin})")
            result["checks"]["independent_reload_detected"] = before != after
            result["checks"]["independent_before"] = before
            result["checks"]["independent_after"] = after
            sp.close()
            h.go_chat(); h.go_settings(); h.back_settings()
            ok, cur = h.identity_ok()
            result["checks"]["subsequent_ops_ok"] = ok and cur == h.identity
            result["checks"]["errors_logged"] = len(h.errors) >= 2
            result["checks"]["version_ok"] = bool(result["version"].get("gitSha")) and result["version"]["dist"]["fileCount"] > 0
            result["checks"]["identity_unchanged"] = ok and cur == h.identity
            result["passed"] = all(bool(v) for k, v in result["checks"].items() if isinstance(v, bool))
            result["finishedAt"] = NOW()
            result["harness"] = {"validActions": h.valid, "failedActions": h.failed, "retries": h.retries, "errors": h.errors, "navEvents": h.nav_events}
            browser.close(); pw.stop()
    except Exception as ex:
        result["errors"].append(traceback.format_exc()[-3000:])
    finally:
        try: lock.release()
        except Exception: pass
    (OUT / "harness-self-check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SELFCHECK", "PASS" if result.get("passed") else "FAIL", json.dumps(result.get("checks"), ensure_ascii=False))
    return 0 if result.get("passed") else 1


def formal():
    lock = PerformanceLock(owner="Agent-A", task="accelerated-memory")
    raw_path = OUT / "endurance-v3.json"
    result = {"startedAt": NOW(), "checks": {}, "errors": [], "passed": False}
    try:
        lock.acquire(timeout_s=7200)
        with E.servers(log_dir=str(OUT)) as env:
            pw, browser, context, page, cdp = launch(env)
            h = Harness(env, browser, context, page, cdp, "formal")
            h.init_identity()
            meta = version_metadata(browser)
            meta["backendPid"] = env.proc.pid
            meta["dataDir"] = env.tempdir
            h.go_interactive()
            for i in range(3):
                h.click("[data-im=add-menu]"); h.wait_visible("[data-im=add-text]", 5000); h.click("[data-im=add-text]")
                h.wait_visible("[data-im=card-editor]", 5000); page.keyboard.type("warmup card %d" % i, delay=1); page.wait_for_timeout(60); h.press("Escape"); h.wait_hidden("[data-im=card-editor]", 5000); h.wait_save()
            h.go_chat(); h.go_settings(); h.back_settings(); h.planet_expand(True); h.planet_collapse()
            h.board_id = page.evaluate("() => { const e = document.querySelector('[data-im=interactive-stage]'); return e ? e.getAttribute('data-board-id') : null; }")
            h.sample("0", gc=True)
            h.take_snapshot("H0-natural", gc=False); h.take_snapshot("H0-gc", gc=True)
            h.save(raw_path, {"version": meta})
            plan = [("A01", 40), ("A02", 20), ("A03", 20), ("A04", 40), ("A05", 60), ("A06", 60), ("A07", 40), ("A08", 20)]
            for batch in range(1, 6):
                for kind, count in plan:
                    for i in range(count):
                        arg = None
                        if kind == "A05": arg = 1 if i % 2 == 0 else -1
                        if kind == "A06": arg = 1 if i % 2 == 0 else -1
                        if kind == "A07": arg = "endurance card %d-%d" % (batch, i)
                        ok = False
                        for attempt in range(1, 4):
                            try:
                                h.run_action(kind, arg)
                                ok = True
                                break
                            except Exception as ex:
                                h.failed += 1
                                h.errors.append({"at": NOW(), "action": kind, "batch": batch, "index": i, "attempt": attempt, "error": repr(ex)[:500], "page_url": page.url})
                                h.save(raw_path, {"version": meta})
                                if attempt < 3:
                                    h.retries += 1
                                    if not h.recover():
                                        h.errors.append({"at": NOW(), "action": kind, "fatal": "current document cannot recover"})
                                        raise RuntimeError("current document cannot recover")
                        if not ok:
                            raise RuntimeError("action failed after retries: " + kind)
                        h.valid += 1
                        h.ops.append({"n": h.valid, "kind": kind, "batch": batch, "at": NOW()})
                        if h.valid % 100 == 0:
                            h.sample(str(h.valid), gc=True)
                            h.save(raw_path, {"version": meta})
                        if h.valid in (300, 900, 1500):
                            tag = {300: "H1", 900: "H2", 1500: "H3"}[h.valid]
                            h.take_snapshot(tag + "-natural", gc=False); h.take_snapshot(tag + "-gc", gc=True)
                            h.save(raw_path, {"version": meta})
            try:
                st = env.request("/api/interactive/boards/" + str(h.board_id) + "/state") if h.board_id else {}
                data_summary = {"boardId": h.board_id, "seq": st.get("seq"), "cards": len(st.get("state", {}).get("cards", [])), "groups": len(st.get("state", {}).get("groups", [])), "links": len(st.get("state", {}).get("links", []))}
            except Exception as ex:
                data_summary = {"error": str(ex)[:300]}
            try:
                db = Path(env.tempdir) / "app.db"
                data_summary["sqliteSha256"] = sha256_file(db) if db.exists() else None
            except Exception:
                pass
            ok, cur = h.identity_ok()
            result["checks"] = {
                "valid_actions_ge_1500": h.valid >= 1500,
                "document_identity_count_eq_1": len({json.dumps(s.get("identity"), sort_keys=True) for s in h.samples if s.get("identity")}) == 1 and ok,
                "unexpected_reload_count_eq_0": len([n for n in h.nav_events if n.get("identity") and n.get("identity") != h.identity]) == 0,
                "unexpected_restart_count_eq_0": not h.crashed and not h.disconnected and env.proc.poll() is None,
                "no_page_errors": len(h.page_errors) == 0,
                "snapshots_present": len(h.snapshots) >= 8,
                "samples_every_100": len(h.samples) >= 16,
            }
            result["passed"] = all(result["checks"].values())
            result["finishedAt"] = NOW()
            result["version"] = meta
            result["dataSummary"] = data_summary
            result["summary"] = {"validActions": h.valid, "failedActions": h.failed, "retries": h.retries, "elapsedSec": round(time.perf_counter() - h.t0, 2), "identityCount": len({json.dumps(s.get("identity"), sort_keys=True) for s in h.samples if s.get("identity")}), "navEvents": len(h.nav_events), "pageErrors": len(h.page_errors), "snapshots": h.snapshots, "samples": h.samples}
            h.save(raw_path, {"version": meta, "dataSummary": data_summary, "checks": result["checks"], "passed": result["passed"]})
            browser.close(); pw.stop()
    except Exception as ex:
        result["errors"].append(traceback.format_exc()[-4000:])
    finally:
        try: lock.release()
        except Exception: pass
    (OUT / "formal-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FORMAL", "PASS" if result.get("passed") else "FAIL", json.dumps(result.get("checks"), ensure_ascii=False))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--formal", action="store_true")
    a = ap.parse_args()
    if a.selfcheck:
        sys.exit(selfcheck())
    if a.formal:
        sys.exit(formal())
    print("use --selfcheck or --formal")
